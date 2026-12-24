from datetime import date

from odoo.exceptions import UserError

from .common import CountryPayrollCase


class TestLeaveHold(CountryPayrollCase):
    """Leave awaiting approval puts the employee on hold: not calculated, the payroll cannot be
    submitted / approved until the leave is decided or the employee is removed."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        LeaveType = cls.env['leave.type']
        cls.lop_type = cls.env.ref('leave_management_rk.leave_type_lop')
        cls.paid_type = LeaveType.search([('is_permission', '=', False), ('sick_pay_tier', '=', False),
                                          ('id', '!=', cls.lop_type.id)], limit=1)

    def _leave(self, employee, start, end=None, state='approved', **extra):
        return self.env['leave.request'].create(dict({
            'user_id': employee.user_id.id, 'leave_type_id': self.paid_type.id, 'start_date': start,
            'end_date': end or start, 'state': state, 'reason': 'test'}, **extra))

    def _fetched(self):
        batch = self._batch(self.cfg_in)
        with self.fake_attendance():
            batch.action_fetch_employees()
        return batch

    def test_h1_pending_leave_holds_employee_and_blocks_submit(self):
        leave = self._leave(self.emp_in, date(2039, 3, 7), date(2039, 3, 8), state='waiting_manager')
        batch = self._fetched()
        line = self._line(batch, self.emp_in)
        self.assertEqual(line.pending_leave_count, 1)
        self.assertEqual(line.state, 'draft')
        self.assertFalse(line.payslip_id, "no payslip while on hold")
        self.assertEqual((line.gross, line.net), (0.0, 0.0), "no salary figures while on hold")
        self.assertEqual(line.paid_leave_days, 0.0, "pending leave is never counted")
        pend = line.leave_detail_ids.filtered(lambda d: d.treatment == 'pending')
        self.assertEqual((pend.leave_request_id, pend.days_in_period), (leave, 2.0))
        self.assertEqual(batch.hold_count, 1)
        self.assertEqual(line.validation_status, 'error')
        res = batch.action_submit()
        self.assertEqual(batch.state, 'calculated', "submission refused")
        self.assertIn('ON HOLD', res['params']['message'])
        self.assertNotIn('not calculated - run', res['params']['message'])
        # approving the leave releases the hold at the next calculation, and it is paid leave
        leave.state = 'manager_approved'
        with self.fake_attendance():
            batch.action_calculate()
        self.assertEqual(line.state, 'draft', "still waiting for HR")
        leave.state = 'approved'
        with self.fake_attendance():
            batch.action_calculate()
        self.assertEqual(line.pending_leave_count, 0)
        self.assertEqual(line.state, 'calculated')
        self.assertTrue(line.payslip_id)
        self.assertGreater(line.net, 0.0)
        rows = {d.treatment: d.days_in_period for d in line.leave_detail_ids}
        self.assertEqual(rows, {'paid': 2.0})
        self.assertEqual(batch.hold_count, 0)
        with self.fake_attendance():
            res = batch.action_submit()
        self.assertEqual(batch.state, 'submitted', res['params']['message'])

    def test_h2_decided_leave_needs_recalculate(self):
        leave = self._leave(self.emp_in, date(2039, 3, 7), state='waiting_manager')
        batch = self._fetched()
        leave.state = 'rejected'
        with self.fake_attendance():
            res = batch.action_submit()
        self.assertEqual(batch.state, 'calculated')
        self.assertIn('ON HOLD', res['params']['message'])
        self.assertIn('has been decided', self._line(batch, self.emp_in).validation_message)

    def test_h3_remove_and_add_back(self):
        self._leave(self.emp_in, date(2039, 3, 7), state='waiting_manager')
        batch = self._fetched()
        line = self._line(batch, self.emp_in)
        slip_count = self.env['hr.payslip'].search_count([('employee_id', '=', self.emp_in.id)])
        line.with_user(self.officer_in).action_remove_from_payroll()
        self.assertFalse(self._line(batch, self.emp_in))
        self.assertIn(self.emp_in, batch.sudo().removed_employee_ids)
        row = batch.sudo().excluded_ids.filtered(lambda x: x.employee_id == self.emp_in)
        self.assertTrue(row.removed)
        self.assertEqual(self.env['hr.payslip'].search_count([('employee_id', '=', self.emp_in.id)]), slip_count)
        # a new Fetch leaves the employee out, and the payroll can go without them
        with self.fake_attendance():
            batch.action_fetch_employees()
        self.assertFalse(self._line(batch, self.emp_in))
        row = batch.sudo().excluded_ids.filtered(lambda x: x.employee_id == self.emp_in)
        self.assertTrue(row.removed)
        self.assertIn('Removed from this payroll', row.reason)
        problems = batch._submission_problems()
        self.assertFalse([p for p in problems if self.emp_in.name in p], problems)
        # Add Back: fetched again, still on hold
        with self.fake_attendance():
            row.with_user(self.officer_in).action_add_back()
        line = self._line(batch, self.emp_in)
        self.assertTrue(line)
        self.assertEqual(line.pending_leave_count, 1)
        self.assertNotIn(self.emp_in, batch.sudo().removed_employee_ids)

    def test_h4_leave_applied_after_submission_blocks_approval(self):
        batch = self._fetched()
        with self.fake_attendance():
            batch.action_calculate()
            res = batch.action_submit()
        self.assertEqual(batch.state, 'submitted', res['params']['message'])
        self._leave(self.emp_in, date(2039, 3, 9), state='waiting_manager')
        with self.assertRaisesRegex(UserError, 'awaiting approval'):
            batch.with_user(self.approver).action_approve()
        self.assertEqual(batch.state, 'submitted')

    def test_h5_draft_leave_ignored(self):
        self._leave(self.emp_in, date(2039, 3, 7), state='draft')
        batch = self._fetched()
        line = self._line(batch, self.emp_in)
        self.assertEqual(line.pending_leave_count, 0)
        self.assertEqual(line.state, 'calculated')
        self.assertFalse(line.leave_detail_ids)

    def test_h6_beyond_balance_split_row(self):
        # Mon 7 - Wed 9 Mar 2039, 2 days beyond the balance: 1 paid row + 2 Loss of Pay row
        self._leave(self.emp_in, date(2039, 3, 7), date(2039, 3, 9), lop_excess_days=2)
        batch = self._fetched()
        line = self._line(batch, self.emp_in)
        rows = {d.treatment: d.days_in_period for d in line.leave_detail_ids}
        self.assertEqual(rows, {'paid': 1.0, 'excess': 2.0})
        self.assertEqual(line.unpaid_leave_days, 2.0)
        self.assertEqual(line.lop_days, 2.0, "the days beyond the balance are Loss of Pay")

    def test_h7_wholly_beyond_balance_only_lop_row(self):
        self._leave(self.emp_in, date(2039, 3, 7), date(2039, 3, 8), lop_excess_days=2)
        batch = self._fetched()
        line = self._line(batch, self.emp_in)
        rows = {d.treatment: d.days_in_period for d in line.leave_detail_ids}
        self.assertEqual(rows, {'excess': 2.0})
        self.assertEqual(line.unpaid_leave_days, 2.0)

    def test_h8_leave_tab_not_editable(self):
        batch = self._fetched()
        line = self._line(batch, self.emp_in)
        with self.assertRaises(UserError):
            line.with_user(self.officer_in).write({'pending_leave_count': 0})

    def test_h9_leave_in_the_next_month_listed_not_counted(self):
        # period 26 Feb - 25 Mar 2039: a request for 29 Mar belongs to the April 2039 payroll
        leave = self._leave(self.emp_in, date(2039, 3, 29), state='waiting_manager')
        approved = self._leave(self.emp_in, date(2039, 2, 20))
        batch = self._fetched()
        line = self._line(batch, self.emp_in)
        self.assertEqual(line.pending_leave_count, 0, "another month's leave never holds this payroll")
        self.assertEqual(line.state, 'calculated')
        rows = line.leave_detail_ids.filtered(lambda d: d.treatment == 'other_period')
        self.assertEqual(rows.leave_request_id, leave | approved)
        self.assertEqual(set(rows.mapped('days_in_period')), {0.0})
        self.assertIn('April 2039 payroll', rows.filtered(lambda d: d.leave_request_id == leave).leave_type)
        self.assertIn('February 2039 payroll', rows.filtered(lambda d: d.leave_request_id == approved).leave_type)
        self.assertEqual(line.paid_leave_days, 0.0)

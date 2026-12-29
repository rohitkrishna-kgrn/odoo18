from datetime import date

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from .common import CountryPayrollCase


@tagged('post_install', '-at_install', 'country_payroll', 'probation')
class TestProbation(CountryPayrollCase):
    """Employee Probation Status: In Probation hides Casual / Sick Leave in Leave (any way a request is made)
    and every leave balance on the payslip; Completed shows the country's Closing Leave Balance (India: Casual
    Leave; Dubai: Annual Leave and Sick Leave)."""

    def setUp(self):
        super().setUp()
        ref = self.env.ref
        self.casual = ref('leave_management_rk.leave_type_casual')
        self.sick_in = ref('leave_management_rk.leave_type_sick')
        self.annual = ref('leave_management_rk.leave_type_annual_dubai')
        self.sick_full = ref('leave_management_rk.leave_type_sick_full_pay_dubai')
        self.sick_half = ref('leave_management_rk.leave_type_sick_half_pay_dubai')
        self.anchor = date(2039, 3, 1)                     # leave month 26 Feb - 25 Mar 2039 (the test payroll)

    def _request(self, employee, ltype, day=date(2039, 3, 2), state='draft'):
        return self.env['leave.request'].create({
            'user_id': employee.user_id.id, 'leave_type_id': ltype.id, 'start_date': day, 'end_date': day,
            'state': state, 'reason': 'test'})

    def _balance(self, employee, ltype, days):
        Balance = self.env['leave.balance']
        row = Balance.search([('user_id', '=', employee.user_id.id), ('leave_type_id', '=', ltype.id),
                              ('date', '=', self.anchor)], limit=1)
        if not row:
            row = Balance.create({'user_id': employee.user_id.id, 'leave_type_id': ltype.id, 'date': self.anchor})
        row.balance = days

    def _html(self, slip):
        html = self.env['ir.actions.report']._render_qweb_html('om_hr_payroll.report_payslip', slip.ids)[0]
        return html.decode() if isinstance(html, bytes) else html

    def test_01_field_and_restricted_types(self):
        self.assertEqual([k for k, _v in self.env['hr.employee']._fields['probation_status'].selection],
                         ['in_probation', 'completed'])
        new = self.env['hr.employee'].create({'name': 'Probation New Joiner'})
        self.assertEqual(new.probation_status, 'in_probation', "a new employee starts In Probation")
        restricted = self.env['leave.type'].search([('probation_restricted', '=', True)])
        self.assertEqual(restricted, self.casual | self.sick_in | self.sick_full | self.sick_half)
        self.assertFalse(self.annual.probation_restricted)

    def test_02_india_in_probation_cannot_request_casual_or_sick(self):
        self.emp_in.sudo().probation_status = 'in_probation'
        for ltype in (self.casual, self.sick_in):
            with self.assertRaises(ValidationError):
                with self.env.cr.savepoint():
                    self._request(self.emp_in, ltype)
        # the dropdown leaves them out
        req = self.env['leave.request'].new({'user_id': self.emp_in.user_id.id})
        self.assertEqual(req.probation_blocked_type_ids._origin, self.casual | self.sick_in | self.sick_full | self.sick_half)
        # other leave (Loss of Pay, Permission ...) is still allowed
        self._request(self.emp_in, self.env.ref('leave_management_rk.leave_type_lop'))
        # completed: allowed again, nothing blocked
        self.emp_in.sudo().probation_status = 'completed'
        req = self._request(self.emp_in, self.casual)
        self.assertFalse(req.probation_blocked_type_ids)

    def test_03_draft_from_before_cannot_be_submitted_or_changed(self):
        draft = self._request(self.emp_in, self.casual)
        self.emp_in.sudo().probation_status = 'in_probation'
        with self.assertRaises(ValidationError):
            draft.action_request()
        with self.assertRaises(ValidationError):
            with self.env.cr.savepoint():
                draft.write({'leave_type_id': self.sick_in.id})

    def test_04_dubai_in_probation_annual_ok_sick_blocked(self):
        self.emp_ae.sudo().probation_status = 'in_probation'
        self._request(self.emp_ae, self.annual)
        for ltype in (self.sick_full, self.sick_half):
            with self.assertRaises(ValidationError):
                with self.env.cr.savepoint():
                    self._request(self.emp_ae, ltype)

    def test_05_india_payslip_closing_casual_only(self):
        self._balance(self.emp_in_low, self.casual, 6.0)
        self._balance(self.emp_in_low, self.sick_in, 3.0)
        batch = self._calculated(self.cfg_in)
        slip = self._line(batch, self.emp_in_low).payslip_id
        rows = dict(slip._payslip_leave_balance())
        self.assertEqual(rows['Closing Casual Leave'], 6.0)
        self.assertNotIn('Closing Sick Leave', rows)
        self.assertFalse([k for k in rows if 'Annual' in k])
        html = self._html(slip)
        self.assertIn('Closing Casual Leave', html)
        self.assertNotIn('Closing Sick Leave', html)
        # In Probation: no leave balance at all on the payslip (Employer Contributions stay)
        self.emp_in_low.sudo().probation_status = 'in_probation'
        self.assertEqual(slip._payslip_leave_balance(), [])
        html = self._html(slip)
        self.assertNotIn('Closing Casual Leave', html)
        self.assertNotIn('Accrued Casual Leave', html)

    def test_06_dubai_payslip_closing_annual_and_sick(self):
        self._balance(self.emp_ae, self.annual, 12.5)
        self._balance(self.emp_ae, self.sick_full, 15.0)
        self._balance(self.emp_ae, self.sick_half, 28.0)
        batch = self._calculated(self.cfg_ae)
        slip = self._line(batch, self.emp_ae).payslip_id
        rows = dict(slip._payslip_leave_balance())
        self.assertEqual(rows['Closing Annual Leave'], 12.5)
        # both Dubai Sick Leave types, each with its own Availed + Closing row
        self.assertEqual(rows['Closing Sick Leave - Full Pay'], 15.0)
        self.assertEqual(rows['Closing Sick Leave - Half Pay'], 28.0)
        self.assertIn('Availed Sick Leave - Full Pay', rows)
        self.assertIn('Availed Sick Leave - Half Pay', rows)
        self.assertNotIn('Closing Sick Leave', rows)
        self.assertFalse([k for k in rows if 'Casual' in k])
        html = self._html(slip)
        self.assertIn('Closing Annual Leave', html)
        self.assertIn('Closing Sick Leave - Full Pay', html)
        self.assertIn('Closing Sick Leave - Half Pay', html)
        # a month before Leave kept balance rows for the two types: entitlement - the tier days used
        self.env['leave.balance'].search([('user_id', '=', self.emp_ae.user_id.id),
                                          ('leave_type_id', 'in', (self.sick_full | self.sick_half).ids)]).unlink()
        self.env['leave.request'].create({
            'user_id': self.emp_ae.user_id.id, 'leave_type_id': self.sick_full.id, 'start_date': date(2039, 3, 2),
            'end_date': date(2039, 3, 4), 'state': 'approved', 'reason': 'test'})
        batch.action_open_sheet()                 # reads Leave again
        rows = dict(slip._payslip_leave_balance())
        self.assertEqual(rows['Availed Sick Leave - Full Pay'], 3.0)
        self.assertEqual(rows['Closing Sick Leave - Full Pay'], 12.0)
        self.assertEqual(rows['Closing Sick Leave - Half Pay'], 30.0)
        self.emp_ae.sudo().probation_status = 'in_probation'
        self.assertEqual(slip._payslip_leave_balance(), [])
        html = self._html(slip)
        self.assertNotIn('LEAVE BALANCE', html)
        self.assertNotIn('Closing Annual Leave', html)

    def test_07_closing_falls_back_to_the_latest_earlier_month(self):
        Balance = self.env['leave.balance']
        user = self.emp_in_low.user_id
        Balance.search([('user_id', '=', user.id), ('leave_type_id', '=', self.casual.id)]).unlink()
        Balance.create({'user_id': user.id, 'leave_type_id': self.casual.id, 'date': date(2039, 1, 1),
                        'balance': 7.0})
        slip = self.env['hr.payslip']
        self.assertEqual(slip._leave_closing_balance(user, self.casual, self.anchor), 7.0)

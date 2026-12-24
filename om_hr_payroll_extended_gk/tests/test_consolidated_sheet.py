from datetime import date

from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import CountryPayrollCase


@tagged('post_install', '-at_install', 'country_payroll')
class TestConsolidatedSheet(CountryPayrollCase):
    """Consolidated Sheet: every employee of a Calculated payroll in one editable grid with what the
    payslip prints; typed values are taken as they are, Save as Draft per row, Submit from the sheet."""

    def _sheet(self, line, user):
        return line.with_user(user).with_context(payroll_sheet=True)

    @staticmethod
    def _slip_total(slip, code):
        return sum(slip.line_ids.filtered(lambda l: l.code == code).mapped('total'))

    def test_s1_open_only_when_calculated(self):
        batch = self._batch(self.cfg_ae)
        with self.assertRaisesRegex(UserError, 'Calculated'):
            batch.action_open_sheet()
        with self.fake_attendance():
            batch.action_fetch_employees()
            batch.action_calculate()
        action = batch.action_open_sheet()
        self.assertEqual((action['type'], action['tag'], action['target']),
                         ('ir.actions.client', 'payroll_country_sheet', 'new'))
        self.assertEqual(action['params'], {'batch_id': batch.id})
        with self.assertRaises(Exception):
            batch.with_user(self.stranger).action_open_sheet()
        # Resubmission Requested: the same buttons as Calculated (the sheet opens and saves; no Fetch)
        batch._system_write({'state': 'resubmit'})
        self.assertEqual(batch.action_open_sheet()['tag'], 'payroll_country_sheet')
        self.assertTrue(batch.with_user(self.officer_ae).sheet_data()['rows'])
        arch = self.env['payroll.country.batch'].get_view(view_type='form')['arch']
        self.assertNotIn("('draft', 'rejected', 'resubmit') or", arch, "no Fetch & Calculate once Resubmission is requested")
        self.assertIn("state not in ('draft', 'rejected') or not line_ids", arch)
        self.assertIn("state not in ('calculated', 'resubmit')", arch)
        batch._system_write({'state': 'calculated'})
        # the sheet: payslip columns of this country, one row per employee
        data = batch.with_user(self.officer_ae).sheet_data()
        keys = [c['key'] for c in data['columns']]
        self.assertIn('bank_iban', keys)
        self.assertNotIn('epf', keys, "Dubai payroll: no India columns")
        self.assertEqual(keys[:2], ['employee_code', 'employee_name'])
        self.assertIn('slip_da', keys)
        cols = {c['key']: c for c in data['columns']}
        self.assertFalse(cols['net']['editable'])
        self.assertTrue(cols['basic']['editable'])
        line = self._line(batch, self.emp_ae)
        row = next(r for r in data['rows'] if r['id'] == line.id)
        self.assertEqual(row['values']['net'], round(line.net, 2))
        self.assertEqual(row['values']['paid_days'], line.paid_days)
        india = self._calculated(self.cfg_in).with_user(self.officer_in).sheet_data()
        self.assertIn('epf', [c['key'] for c in india['columns']])
        self.assertNotIn('bank_iban', [c['key'] for c in india['columns']])

    def test_s2_each_payslip_row_is_editable(self):
        batch = self._calculated(self.cfg_in)
        line = self._line(batch, self.emp_in)
        sheet = self._sheet(line, self.officer_in)
        with self.fake_attendance():
            sheet.write({'slip_da': 1500.0, 'slip_travel': 800.0, 'slip_medical': 300.0, 'slip_allowance': 400.0,
                         'slip_pt': 200.0, 'slip_deduction': 150.0, 'slip_adhoc': 50.0})
        slip = line.payslip_id
        for code, amount in (('DA', 1500.0), ('Travel', 800.0), ('Medical', 300.0), ('ALLOWANCE', 400.0),
                             ('PT', -200.0), ('DEDUCTION', -150.0), ('ADHOC_DED', -50.0)):
            self.assertAlmostEqual(self._slip_total(slip, code), amount, places=2, msg=code)
        self.assertAlmostEqual(line.other_allowances, 3000.0, places=2)
        self.assertAlmostEqual(line.other_deductions, 400.0, places=2)
        self.assertAlmostEqual(line.net, self._slip_total(slip, 'NET'), places=2)
        self.assertTrue({'slip_da', 'slip_pt'} <= line._manual())
        # typed rows survive a recalculation
        with self.fake_attendance():
            batch.action_recalculate()
        self.assertAlmostEqual(self._slip_total(line.payslip_id, 'DA'), 1500.0, places=2)
        self.assertAlmostEqual(line.slip_adhoc, 50.0, places=2)
        # the popup's Other Allowances total replaces the typed rows
        with self.fake_attendance():
            line.with_user(self.officer_in).write({'other_allowances': 1000.0})
        self.assertFalse(line._manual() & {'slip_da', 'slip_travel', 'slip_medical', 'slip_allowance'})
        self.assertAlmostEqual(line.other_allowances, 1000.0, places=2)

    def test_s3_no_minimum_loss_of_pay_in_the_sheet(self):
        self.worked_overrides = {self.emp_ae.id: {'present': 23.0, 'late': 8.0}}   # 1 day absent, no leave
        batch = self._calculated(self.cfg_ae)
        line = self._line(batch, self.emp_ae)
        self.assertEqual(line.min_lop_days, 1.0)
        with self.fake_attendance():
            self._sheet(line, self.officer_ae).write({'lop_days': 0.0, 'lop_amount': 0.0})
        self.assertTrue(line.lop_floor_waived)
        self.assertEqual((line.lop_days, line.payslip_id.lop_days, line.lop_amount), (0.0, 0.0, 0.0))
        self.assertEqual(line.paid_days, line.working_days)
        with self.fake_attendance():
            batch.action_recalculate()
        self.assertEqual(line.lop_days, 0.0, "typed in the sheet: kept as typed")
        # Reset Manual Changes brings the record-based minimum back
        with self.fake_attendance():
            line.with_user(self.officer_ae).action_reset_manual()
        self.assertFalse(line.lop_floor_waived)
        self.assertGreaterEqual(line.lop_days, 1.0)

    def test_s4_paid_days_sets_loss_of_pay(self):
        batch = self._calculated(self.cfg_ae)
        line = self._line(batch, self.emp_ae)
        with self.fake_attendance():
            self._sheet(line, self.officer_ae).write({'paid_days': line.working_days - 2.5})
        self.assertEqual((line.lop_days, line.payslip_id.lop_days), (2.5, 2.5))
        self.assertEqual(line.paid_days, line.working_days - 2.5)
        # payslip: Work Days = working days only (no weekly offs / public holidays), Paid = Work - LOP
        slip = line.payslip_id
        self.assertLess(line.working_days, line.total_days)
        self.assertEqual((slip.work_days, slip.paid_days, slip.lop_days),
                         (line.working_days, line.working_days - 2.5, 2.5))
        html = self.env['ir.actions.report']._render_qweb_html('om_hr_payroll.report_payslip', slip.ids)[0]
        html = html.decode() if isinstance(html, bytes) else html
        self.assertRegex(html, r'Paid Days</div>\s*<div class="rkps_v"><span[^>]*>\s*%s' % int(line.working_days - 2.5))

    def test_s5_save_as_draft_then_submit_from_the_sheet(self):
        batch = self._calculated(self.cfg_ae)
        line = self._line(batch, self.emp_ae)
        officer_batch = batch.with_user(self.officer_ae)
        with self.fake_attendance():
            data = officer_batch.sheet_save({str(line.id): {'basic': '7000', 'joining_date': '2031-02-03'}},
                                            [line.id])
        self.assertTrue(line.sheet_saved_on)
        self.assertEqual(line.sheet_saved_by, self.officer_ae)
        self.assertEqual(batch.state, 'calculated', "Save as Draft never submits")
        self.assertAlmostEqual(self._slip_total(line.payslip_id, 'BASIC'), 7000.0, places=2)
        self.assertEqual(str(self.emp_ae.sudo().doj), '2031-02-03')
        row = next(r for r in data['rows'] if r['id'] == line.id)
        self.assertEqual(row['values']['basic'], 7000.0)
        self.assertTrue(row['saved'])
        with self.assertRaisesRegex(UserError, 'not a number'):
            officer_batch.sheet_save({str(line.id): {'basic': 'abc'}})
        # cells typed but not saved yet are saved by Submit, then the payroll is submitted
        with self.fake_attendance():
            res = officer_batch.sheet_submit({str(line.id): {'paid_days': line.working_days - 1}})
        self.assertTrue(res['submitted'], res['message'])
        self.assertEqual(batch.state, 'submitted')
        self.assertEqual(line.lop_days, 1.0, "typed Paid Days -> Loss of Pay Days")
        with self.assertRaisesRegex(UserError, 'no longer be changed'):
            officer_batch.sheet_save({str(line.id): {'basic': '1'}})

    def test_s5b_submit_refused_keeps_the_saved_cells(self):
        """A leave awaiting approval still stops Submit from the sheet; the typed cells are saved."""
        lop_type = self.env.ref('leave_management_rk.leave_type_lop')
        paid_type = self.env['leave.type'].search([('is_permission', '=', False), ('sick_pay_tier', '=', False),
                                                   ('id', '!=', lop_type.id)], limit=1)
        self.env['leave.request'].create({
            'user_id': self.emp_ae.user_id.id, 'leave_type_id': paid_type.id, 'start_date': date(2039, 3, 7),
            'end_date': date(2039, 3, 7), 'state': 'waiting_manager', 'reason': 'test'})
        batch = self._calculated(self.cfg_ae)
        line = self._line(batch, self.emp_ae)
        self.assertTrue(line.pending_leave_count)
        with self.fake_attendance():
            res = batch.with_user(self.officer_ae).sheet_submit({str(line.id): {'basic': '6500'}})
        self.assertFalse(res['submitted'])
        self.assertIn('ON HOLD', res['message'])
        self.assertEqual(batch.state, 'calculated')
        self.assertAlmostEqual(line.basic, 6500.0, places=2)
        self.assertTrue(line.sheet_saved_on)

    def test_s6_employee_details_follow_the_employee(self):
        batch = self._calculated(self.cfg_in)
        line = self._line(batch, self.emp_in)
        with self.fake_attendance():
            self._sheet(line, self.officer_in).write({'employee_pan': 'ABCDE1234F', 'employee_uan': '100200300400'})
        self.assertEqual(self.emp_in.sudo().pan_no, 'ABCDE1234F')
        self.assertEqual(self.emp_in.sudo().uan_pf_no, '100200300400')
        self.assertEqual(line.employee_pan, 'ABCDE1234F')
        # changed on the employee: the open payroll line follows
        self.emp_in.sudo().esi_no = '3100123456'
        self.assertEqual(line.employee_esi_no, '3100123456')

    def test_s7_attendance_and_leave_columns_drive_loss_of_pay(self):
        """The popup's Attendance / Leave tabs are sheet columns too: typed there, Loss of Pay Days
        follows them (even after LOP was typed), and the payslip prints Work / Paid / LOP Days to match."""
        batch = self._calculated(self.cfg_in)
        line = self._line(batch, self.emp_in)
        officer_batch = batch.with_user(self.officer_in)
        data = officer_batch.sheet_data()
        cols = {c['key']: c for c in data['columns']}
        for key in ('working_days', 'present_days', 'late_deduct_days', 'late_arrivals', 'worked_hours',
                    'work_from_home', 'paid_leave_days', 'unpaid_leave_days'):
            self.assertTrue(cols[key]['editable'], key)
        for key in ('absent_lop_days', 'pending_leave_count', 'min_lop_days', 'sandwich_days'):
            self.assertFalse(cols[key]['editable'], key)
        self.assertEqual((cols['work_from_home']['kind'], cols['late_arrivals']['kind']), ('bool', 'int'))
        self.assertEqual(cols['working_days']['group'], 'Payslip Details')
        self.assertEqual(cols['working_days']['label'], 'Work Days')
        self.assertEqual(cols['total_days']['label'], 'Days in Period')
        self.assertEqual(cols['unpaid_leave_days']['group'], 'Leave')
        self.assertIn('absent_is_lop', data['batch'])
        self.assertNotIn('work_from_home', [c['key'] for c in self._calculated(self.cfg_ae)
                                            .with_user(self.officer_ae).sheet_data()['columns']])
        working = line.working_days
        with self.fake_attendance():
            officer_batch.sheet_save({str(line.id): {'lop_days': '0'}})
        self.assertEqual(line.lop_days, 0.0)
        # attendance typed after the LOP: Loss of Pay follows the attendance again
        with self.fake_attendance():
            officer_batch.sheet_save({str(line.id): {'present_days': working - 2, 'paid_leave_days': 0,
                                                     'unpaid_leave_days': 1, 'late_deduct_days': 0.5,
                                                     'late_arrivals': '6', 'half_days': 1}})
        expected = line._policy_lop_days(0.5, 1.0, line.unpaid_weekly_off_days, 2.0)
        self.assertNotIn('lop_days', line._manual())
        self.assertEqual((line.present_days, line.absent_days, line.late_arrivals), (working - 2, 2.0, 6))
        self.assertEqual(line.lop_days, expected)
        slip = line.payslip_id
        self.assertEqual((slip.work_days, slip.lop_days, slip.paid_days),
                         (line.working_days, line.lop_days, line.paid_days))
        self.assertEqual(line.paid_days, line.working_days - line.lop_days)
        self.assertAlmostEqual(line.net, self._slip_total(slip, 'NET'), places=2)
        # typed values are kept by a recalculation
        with self.fake_attendance():
            batch.action_recalculate()
        self.assertEqual((line.present_days, line.lop_days), (working - 2, expected))
        # Work From Home typed as text
        with self.fake_attendance():
            officer_batch.sheet_save({str(line.id): {'work_from_home': 'Yes'}})
        self.assertTrue(line.work_from_home)
        self.assertTrue(line.wfh_deduction)

    def _sheet_notes(self, line):
        return line.sudo().message_ids.filtered(lambda m: 'Consolidated Sheet - manual change' in (m.body or ''))

    def test_s8_typed_cells_are_noted_in_the_employee_payroll_chatter(self):
        batch = self._calculated(self.cfg_in)
        line = self._line(batch, self.emp_in)
        officer_batch = batch.with_user(self.officer_in)
        old_basic, old_paid = '{:,.2f}'.format(line.basic), '{:,.2f}'.format(line.paid_days)
        others = {l.id: len(l.sudo().message_ids) for l in batch.line_ids - line}
        before = line.sudo().message_ids
        with self.fake_attendance():
            officer_batch.sheet_save({str(line.id): {
                'basic': '12345.5', 'slip_da': '1500', 'job_name': line.job_name or '', 'work_from_home': 'Yes',
                'paid_days': line.paid_days - 1, 'joining_date': '2031-02-03', 'employee_pan': '<b>X</b>'}}, [line.id])
        self.env.flush_all()
        self.cr.precommit.run()
        note = self._sheet_notes(line)
        self.assertEqual(len(note), 1, "one note per row and save, every changed field in it")
        self.assertEqual(line.sudo().message_ids - before, note, "no second note from field tracking")
        self.assertEqual((note.author_id, note.create_uid), (self.officer_in.partner_id, self.officer_in))
        self.assertEqual(note.subtype_id, self.env.ref('mail.mt_note'))
        for text in ('User Name: %s' % self.officer_in.name, 'Date &amp; Time: ', 'Field Name', 'Previous Value',
                     'Updated Value', '<td>Basic Salary</td><td>%s</td><td>12,345.50</td>' % old_basic,
                     '<td>Special Allowance</td><td>0.00</td><td>1,500.00</td>',
                     '<td>Work From Home</td><td>No</td><td>Yes</td>',
                     '<td>Paid Days</td><td>%s</td><td>%s</td>' % (old_paid, '{:,.2f}'.format(line.paid_days)),
                     '<td>03/02/2031</td>', '&lt;b&gt;X&lt;/b&gt;'):
            self.assertIn(text, note.body)
        self.assertNotIn('<td>Designation</td>', note.body, "typed but not changed")
        self.assertNotIn('<td>Net Pay</td>', note.body, "calculated, not typed")
        self.assertEqual({l.id: len(l.sudo().message_ids) for l in batch.line_ids - line}, others)
        # an audit entry: its own author cannot rewrite it
        with self.assertRaisesRegex(UserError, 'comment'):
            line.sudo()._message_update_content(note, 'changed')
        # another user's change: a separate note under their own name
        with self.fake_attendance():
            batch.with_user(self.payroll_admin).sheet_save({str(line.id): {'basic': '13000'}})
        latest = self._sheet_notes(line) - note
        self.assertEqual(latest.author_id, self.payroll_admin.partner_id)
        self.assertIn('<td>Basic Salary</td><td>12,345.50</td><td>13,000.00</td>', latest.body)
        # saved again with the same value / without any typed cell: nothing to note
        with self.fake_attendance():
            officer_batch.sheet_save({str(line.id): {'basic': '13000'}}, [line.id])
            officer_batch.sheet_save({}, [line.id])
        self.assertEqual(len(self._sheet_notes(line)), 2)
        # cells saved by Submit for Approval are noted too
        with self.fake_attendance():
            officer_batch.sheet_submit({str(line.id): {'slip_pt': '200'}})
        self.assertEqual(len(self._sheet_notes(line)), 3)

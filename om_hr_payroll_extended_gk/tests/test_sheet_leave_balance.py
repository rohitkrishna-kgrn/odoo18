from datetime import date

from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import CountryPayrollCase

KEYS = ('leave_accrued', 'leave_availed', 'leave_closing', 'sick_availed', 'sick_closing', 'sick_half_availed',
        'sick_half_closing')


@tagged('post_install', '-at_install', 'country_payroll')
class TestSheetLeaveBalance(CountryPayrollCase):
    """Consolidated Sheet > Leave Balance columns (from Leave, editable) = the payslip's Leave Balance, and the
    payslip prints the sheet's values only."""

    def setUp(self):
        super().setUp()
        ref = self.env.ref
        self.casual = ref('leave_management_rk.leave_type_casual')
        self.sick_in = ref('leave_management_rk.leave_type_sick')
        self.annual = ref('leave_management_rk.leave_type_annual_dubai')
        self.sick_full = ref('leave_management_rk.leave_type_sick_full_pay_dubai')
        self.sick_half = ref('leave_management_rk.leave_type_sick_half_pay_dubai')

    def _balance(self, employee, ltype, days):
        Balance = self.env['leave.balance']
        key = {'user_id': employee.user_id.id, 'leave_type_id': ltype.id, 'date': date(2039, 3, 1)}
        row = Balance.search([(k, '=', v) for k, v in key.items()], limit=1) or Balance.create(key)
        row.balance = days

    def _leave(self, employee, ltype, start, end=None):
        return self.env['leave.request'].create({
            'user_id': employee.user_id.id, 'leave_type_id': ltype.id, 'start_date': start, 'end_date': end or start,
            'state': 'approved', 'reason': 'test'})

    def _html(self, slip):
        html = self.env['ir.actions.report']._render_qweb_html('om_hr_payroll.report_payslip', slip.ids)[0]
        return html.decode() if isinstance(html, bytes) else html

    def _row(self, data, line):
        return next(r for r in data['rows'] if r['id'] == line.id)

    def _figures(self, line):
        return tuple(line[k] for k in KEYS)

    def test_01_india_columns_fetched_per_employee(self):
        self._leave(self.emp_in, self.casual, date(2039, 3, 2))
        self._leave(self.emp_in, self.sick_in, date(2039, 3, 3))
        self._balance(self.emp_in, self.casual, 4.0)
        self._balance(self.emp_in_low, self.casual, 9.0)
        batch = self._calculated(self.cfg_in)
        data = batch.with_user(self.officer_in).sheet_data()
        keys = [c['key'] for c in data['columns']]
        self.assertEqual([(c['label'], c['editable']) for c in data['columns'] if c['group'] == 'Leave Balance'],
                         [('Accrued Casual Leave', True), ('Availed Casual Leave', True),
                          ('Closing Casual Leave', True), ('Availed Sick Leave', True)])
        self.assertEqual(keys[keys.index('pending_leave_count') + 1], 'leave_accrued', "next to the Leave columns")
        self.assertEqual(keys[-1], 'payslip_check')
        high, low = self._line(batch, self.emp_in), self._line(batch, self.emp_in_low)
        self.assertEqual([self._row(data, high)['values'][k] for k in KEYS[:4]], [5.0, 1.0, 4.0, 1.0])
        self.assertEqual([self._row(data, low)['values'][k] for k in KEYS[:4]], [9.0, 0.0, 9.0, 0.0])
        for line in high | low:
            self.assertEqual(self._row(data, line)['values']['payslip_check'], 'Same')

    def test_02_dubai_columns(self):
        self._leave(self.emp_ae, self.sick_full, date(2039, 3, 2), date(2039, 3, 4))
        self._balance(self.emp_ae, self.annual, 12.5)
        self._balance(self.emp_ae, self.sick_full, 12.0)
        self._balance(self.emp_ae, self.sick_half, 30.0)
        batch = self._calculated(self.cfg_ae)
        data = batch.with_user(self.officer_ae).sheet_data()
        self.assertEqual([c['label'] for c in data['columns'] if c['group'] == 'Leave Balance'],
                         ['Accrued Annual Leave', 'Availed Annual Leave', 'Closing Annual Leave',
                          'Availed Sick Leave - Full Pay', 'Closing Sick Leave - Full Pay',
                          'Availed Sick Leave - Half Pay', 'Closing Sick Leave - Half Pay'])
        line = self._line(batch, self.emp_ae)
        self.assertEqual(self._figures(line), (12.5, 0.0, 12.5, 3.0, 12.0, 0.0, 30.0))
        self.assertEqual(line.payslip_id._payslip_leave_balance(), [
            ('Accrued Annual Leave', 12.5), ('Availed Annual Leave', 0.0), ('Closing Annual Leave', 12.5),
            ('Availed Sick Leave - Full Pay', 3.0), ('Closing Sick Leave - Full Pay', 12.0),
            ('Availed Sick Leave - Half Pay', 0.0), ('Closing Sick Leave - Half Pay', 30.0)])
        with self.fake_attendance():
            batch.with_user(self.officer_ae).sheet_save({str(line.id): {'sick_availed': '5', 'sick_half_availed': '2'}})
        self.assertEqual(self._figures(line)[3:], (5.0, 10.0, 2.0, 28.0))
        self.assertEqual(self._row(batch.with_user(self.officer_ae).sheet_data(), line)['values']['payslip_check'],
                         'Same')

    def test_03_typed_values_reach_the_payslip_and_stay(self):
        self._balance(self.emp_in, self.casual, 4.0)
        batch = self._calculated(self.cfg_in)
        line = self._line(batch, self.emp_in)
        other = self._line(batch, self.emp_in_low)
        before, net = self._figures(other), line.net
        officer = batch.with_user(self.officer_in)
        with self.fake_attendance():
            data = officer.sheet_save({str(line.id): {'leave_accrued': '7.5', 'leave_availed': '2'}}, [line.id])
        self.assertEqual(self._figures(line)[:3], (7.5, 2.0, 5.5), "Closing follows Accrued - Availed")
        self.assertEqual(self._row(data, line)['values']['leave_closing'], 5.5)
        html = self._html(line.payslip_id)
        for label, value in (('Accrued', '7.5'), ('Availed', '2'), ('Closing', '5.5')):
            self.assertRegex(html, r'%s Casual Leave</span></div>\s*<div class="rkps_icell rkps_r"><span>%s</span>'
                             % (label, value))
        self.assertEqual(line.net, net, "the leave balance never changes the pay")
        self.assertEqual(self._figures(other), before)
        note = line.sudo().message_ids.filtered(lambda m: 'Consolidated Sheet - manual change' in (m.body or ''))
        self.assertIn('<td>Accrued Casual Leave</td><td>4.00</td><td>7.50</td>', note.body)
        # typed Closing wins; Leave changes later: only what was not typed follows it
        with self.fake_attendance():
            officer.sheet_save({str(line.id): {'leave_closing': '1'}})
            self._balance(self.emp_in, self.casual, 10.0)
            self._balance(self.emp_in_low, self.casual, 10.0)
            batch.action_recalculate()
        self.assertEqual(self._figures(line)[:3], (7.5, 2.0, 1.0))
        self.assertEqual(self._figures(other)[:3], (10.0, 0.0, 10.0))
        # Reset Manual Changes: back to Leave
        with self.fake_attendance():
            line.with_user(self.officer_in).action_reset_manual()
        self.assertEqual(self._figures(line)[:3], (10.0, 0.0, 10.0))

    def test_04_opening_the_sheet_reads_leave_again_until_submitted(self):
        batch = self._calculated(self.cfg_in)
        line = self._line(batch, self.emp_in)
        self._balance(self.emp_in, self.casual, 6.0)
        batch.with_user(self.officer_in).action_open_sheet()
        self.assertEqual(line.leave_closing, 6.0)
        batch._system_write({'state': 'approved'})
        self._balance(self.emp_in, self.casual, 1.0)
        line._refresh_leave_balance()
        self.assertEqual(line.leave_closing, 6.0, "approved: stays as paid")
        self.assertEqual(dict(line.payslip_id._payslip_leave_balance())['Closing Casual Leave'], 6.0)

    def test_05_in_probation_locked(self):
        batch = self._calculated(self.cfg_in)
        line = self._line(batch, self.emp_in)
        self.emp_in.sudo().probation_status = 'in_probation'
        self.assertFalse(line.leave_balance_applies)
        row = self._row(batch.with_user(self.officer_in).sheet_data(), line)
        self.assertTrue(set(KEYS) <= set(row['readonly']))
        self.assertEqual(line.payslip_id._payslip_leave_balance(), [])
        with self.assertRaisesRegex(UserError, 'In Probation'):
            batch.with_user(self.officer_in).sheet_save({str(line.id): {'leave_accrued': '3'}})

    def test_06_payslip_prints_the_sheet_and_the_check_finds_differences(self):
        dept = self.env['hr.department'].create({'name': 'Sheet Test Department'})
        batch = self._calculated(self.cfg_in)
        line = self._line(batch, self.emp_in)
        slip = line.payslip_id
        officer = batch.with_user(self.officer_in)
        with self.fake_attendance():
            officer.sheet_save({str(line.id): {
                'employee_name': 'Sheet Name', 'employee_code': 'SH-77', 'job_name': 'Sheet Designation',
                'department_name': dept.name, 'employee_pan': 'ABCDE1234F', 'employee_uan': '100200300400',
                'bank_account': '9988776655', 'joining_date': '2031-02-03', 'slip_da': '1500'}})
        row = self._row(officer.sheet_data(), line)['values']
        self.assertEqual((row['department_name'], row['leave_country'], row['date_from'], row['date_to']),
                         (dept.name, 'India', '2039-02-26', '2039-03-25'))
        self.assertEqual(row['payslip_check'], 'Same')
        html = self._html(slip)
        for text in ('Sheet Name', 'SH-77', 'Sheet Designation', dept.name, 'ABCDE1234F', '100200300400',
                     '9988776655', '02/03/2031', '1,500.00', line.company_id.name):
            self.assertIn(text, html)
        # the payslip changed behind the sheet's back
        slip.line_ids.filtered(lambda l: l.code == 'BASIC').amount += 100
        check = self._row(officer.sheet_data(), line)
        self.assertFalse(check['check_ok'])
        self.assertIn('Basic Salary', check['values']['payslip_check'])

    def test_07_employer_contributions_are_the_sheets(self):
        contract = self.emp_in.contract_ids[:1]
        contract.write({'epf_amount': 2400.0})
        batch = self._calculated(self.cfg_in)
        line = self._line(batch, self.emp_in)
        with self.fake_attendance():
            batch.with_user(self.officer_in).sheet_save({str(line.id): {'pf_employer_eps': '1000'}})
        rows = dict(line.payslip_id._payslip_employer_contributions())
        self.assertEqual((rows['Employer EPS'], rows['Employer EPF']), (1000.0, line.pf_employer_epf))

    def test_08_payslip_outside_country_payroll_reads_leave_and_employee(self):
        self._balance(self.emp_in, self.casual, 4.0)
        slip = self.env['hr.payslip'].create({
            'employee_id': self.emp_in.id, 'contract_id': self.emp_in.contract_ids[:1].id, 'name': 'direct',
            'struct_id': self.structure.id, 'date_from': date(2039, 2, 26), 'date_to': date(2039, 3, 25)})
        self.assertEqual(dict(slip._payslip_leave_balance())['Closing Casual Leave'], 4.0)
        self.assertIn(self.emp_in.name, self._html(slip))

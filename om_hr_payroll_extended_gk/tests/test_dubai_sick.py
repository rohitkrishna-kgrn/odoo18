"""Dubai Sick Leave pay (client requirement 2026-11-30): approved Sick Leave days of a
leave year (26 Dec - 25 Dec) are counted in date order across requests and payroll months:
days 1-15 full pay, 16-45 half pay, beyond 45 as set in Payroll Settings.

Example from the requirement: AED 6,000 a month, a 30-day period (daily AED 200), 20 sick
days -> 15 x 200 + 5 x 100 = AED 3,500 for the sick days, i.e. a deduction of AED 500."""
from datetime import date, timedelta

from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import CountryPayrollCase

D = date
MAY = ('5', '2039')     # 26 Apr 2039 - 25 May 2039: 30 days (daily salary 6,000 / 30 = 200)
APRIL = ('4', '2039')   # 26 Mar 2039 - 25 Apr 2039: 31 days


@tagged('post_install', '-at_install', 'country_payroll', 'dubai_sick')
class TestDubaiSickLeave(CountryPayrollCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        # these tests read leave pay through the real engine with no attendance recorded: the
        # days that are neither leave nor attended are not what is tested here
        (cls.cfg_ae | cls.cfg_in).absent_is_lop = False
        cls.Leave = env['leave.request'].sudo()
        cls.t_full = env.ref('leave_management_rk.leave_type_sick_full_pay_dubai')
        cls.t_half = env.ref('leave_management_rk.leave_type_sick_half_pay_dubai')
        cls.t_legacy = env.ref('leave_management_rk.leave_type_sick')
        cls.t_annual = env.ref('leave_management_rk.leave_type_annual_dubai')
        cls.t_lop = env.ref('leave_management_rk.leave_type_lop')
        cls.t_casual = env.ref('leave_management_rk.leave_type_casual')
        cls.emp = cls._employee('PC Sick Dubai', 'dubai', cls.co_ae, wage=6000, basic_salary=6000)
        cls.user = cls.emp.user_id
        cls.Params = env['ir.config_parameter'].sudo()
        cls.Params.set_param('om_hr_payroll.dubai_sick_beyond_policy', False)
        cls.Params.set_param('om_hr_payroll.dubai_sick_beyond_percent', False)

    # ------------------------------------------------------------ helpers
    def leave(self, start, days, ltype=None, state='approved', half=False, user=None):
        end = start if half else start + timedelta(days=days - 1)
        return self.Leave.create({
            'user_id': (user or self.user).id, 'leave_type_id': (ltype or self.t_full).id,
            'start_date': start, 'end_date': end, 'is_half_day': half, 'state': state,
            'reason': 'test'})

    def split(self, start, end, user=None):
        return self.Leave.get_dubai_sick_pay_split(user or self.user, start, end)

    def assertSplit(self, split, full, half, beyond=0.0):
        self.assertEqual((split['full_pay_days'], split['half_pay_days'], split['beyond_days']),
                         (full, half, beyond))

    def calc(self, month_year, employee=None):
        """Country Payroll line of a Dubai (or India) batch, calculated with the real
        Payroll worked days (leave + attendance)."""
        employee = employee or self.emp
        india = employee.country_for_leave == 'india'
        cfg, company = (self.cfg_in, self.co_in) if india else (self.cfg_ae, self.co_ae)
        user = self.officer_in if india else self.officer_ae
        batch = self.Batch.with_user(user).with_company(company).with_context(payroll_no_autofetch=True).create({
            'payroll_country_id': cfg.id, 'month': month_year[0], 'year': month_year[1],
            'company_ids': [(6, 0, company.ids)]})
        batch.action_fetch_employees()
        self._keep_only(batch, employee)
        batch.action_calculate()
        line = self._line(batch, employee)
        self.assertTrue(line, "employee not fetched")
        return line

    def slip_total(self, line, code):
        return sum(line.sudo().payslip_id.line_ids.filtered(lambda l: l.code == code).mapped('total'))

    # ------------------------------------------------------------ 1-6: cumulative tiers
    def test_01_five_days_full_pay(self):
        self.leave(D(2039, 4, 26), 5)
        self.assertSplit(self.split(D(2039, 4, 26), D(2039, 5, 25)), 5, 0)

    def test_02_fifteen_days_full_pay(self):
        self.leave(D(2039, 4, 26), 15)
        self.assertSplit(self.split(D(2039, 4, 26), D(2039, 5, 25)), 15, 0)

    def test_03_sixteen_days(self):
        self.leave(D(2039, 4, 26), 16)
        self.assertSplit(self.split(D(2039, 4, 26), D(2039, 5, 25)), 15, 1)

    def test_04_twenty_days_requirement_example(self):
        """AED 6,000, 30-day period, 20 sick days: deduction AED 500, sick days paid AED 3,500."""
        self.leave(D(2039, 4, 26), 20)
        line = self.calc(MAY)
        self.assertEqual(line.total_days, 30)
        self.assertEqual((line.sick_full_pay_days, line.sick_half_pay_days), (15, 5))
        self.assertAlmostEqual(self.slip_total(line, 'SICK_HALF_PAY'), -500.0, places=2)
        self.assertAlmostEqual(line.sick_deduction, 500.0, places=2)
        self.assertAlmostEqual(self.slip_total(line, 'LOP'), 0.0, places=2,
                               msg="sick days must not also be charged as Loss of Pay")
        self.assertEqual(line.lop_days, 0)
        self.assertAlmostEqual(line.lop_amount, 500.0, places=2)   # LOP Deduction carries the sick deduction
        self.assertAlmostEqual(line.gross, 6000.0, places=2)
        self.assertAlmostEqual(line.net, 5500.0, places=2)
        # 20 sick days at full rate would be 4,000; paid 3,500
        self.assertAlmostEqual(20 * 200 - line.sick_deduction, 3500.0, places=2)

    def test_05_thirty_days(self):
        self.leave(D(2039, 4, 26), 30)
        self.assertSplit(self.split(D(2039, 4, 26), D(2039, 5, 25)), 15, 15)
        line = self.calc(MAY)
        self.assertAlmostEqual(line.sick_deduction, 15 * 200 * 0.5, places=2)

    def test_06_forty_five_days_over_two_periods(self):
        self.leave(D(2039, 3, 26), 45)                      # 26 Mar - 9 May
        self.assertSplit(self.split(D(2039, 3, 26), D(2039, 4, 25)), 15, 16)
        self.assertSplit(self.split(D(2039, 4, 26), D(2039, 5, 25)), 0, 14)
        line = self.calc(MAY)
        self.assertAlmostEqual(line.sick_deduction, 14 * 200 * 0.5, places=2)

    # ------------------------------------------------------------ 7-8: across months
    def test_07_requests_in_different_payroll_months(self):
        self.leave(D(2039, 4, 1), 10)                       # April period
        self.leave(D(2039, 5, 1), 10)                       # May period: days 11-20 of the year
        self.assertSplit(self.split(D(2039, 3, 26), D(2039, 4, 25)), 10, 0)
        self.assertSplit(self.split(D(2039, 4, 26), D(2039, 5, 25)), 5, 5)
        april = self.calc(APRIL)
        self.assertAlmostEqual(april.sick_deduction, 0.0, places=2)
        may = self.calc(MAY)
        self.assertAlmostEqual(may.sick_deduction, 500.0, places=2)

    def test_08_request_spanning_two_periods(self):
        self.leave(D(2039, 4, 1), 8)                        # days 1-8
        self.leave(D(2039, 4, 16), 20)                      # 16 Apr - 5 May: days 9-28
        self.assertSplit(self.split(D(2039, 3, 26), D(2039, 4, 25)), 15, 3)   # 8 + 7 full, 3 half
        self.assertSplit(self.split(D(2039, 4, 26), D(2039, 5, 25)), 0, 10)

    # ------------------------------------------------------------ 9: states
    def test_09_only_approved_requests_count(self):
        self.leave(D(2039, 4, 1), 10)
        for state, start in (('waiting_manager', D(2039, 4, 11)), ('manager_approved', D(2039, 4, 21)),
                             ('rejected', D(2039, 5, 1)), ('cancelled', D(2039, 5, 11)), ('draft', D(2039, 5, 15))):
            self.leave(start, 8, state=state)
        self.leave(D(2039, 5, 20), 6)                       # approved: days 11-16
        self.assertSplit(self.split(D(2039, 3, 26), D(2039, 4, 25)), 10, 0)
        self.assertSplit(self.split(D(2039, 4, 26), D(2039, 5, 25)), 5, 1)

    # ------------------------------------------------------------ 10: nothing else changes
    def test_10_other_leave_types_unaffected(self):
        self.leave(D(2039, 5, 2), 5, ltype=self.t_annual)   # paid Annual Leave
        line = self.calc(MAY)
        self.assertFalse(line.sick_full_pay_days or line.sick_half_pay_days)
        self.assertAlmostEqual(self.slip_total(line, 'SICK_HALF_PAY'), 0.0, places=2)
        self.assertAlmostEqual(line.net, 6000.0, places=2)

    def test_10b_unpaid_leave_still_lop(self):
        self.leave(D(2039, 5, 2), 2, ltype=self.t_lop)
        self.leave(D(2039, 4, 26), 20)                      # 15 full + 5 half
        line = self.calc(MAY)
        self.assertEqual(line.lop_days, 2)
        self.assertAlmostEqual(self.slip_total(line, 'LOP'), -400.0, places=2)
        self.assertAlmostEqual(self.slip_total(line, 'SICK_HALF_PAY'), -500.0, places=2)
        self.assertAlmostEqual(line.lop_amount, 900.0, places=2)
        self.assertAlmostEqual(line.net, 5100.0, places=2)

    def test_10c_india_untouched(self):
        india_user = self.emp_in_low.user_id
        self.leave(D(2039, 5, 4), 1, ltype=self.t_legacy, user=india_user)
        self.assertFalse(self.emp_in_low.country_for_leave == 'dubai')
        line = self.calc(MAY, self.emp_in_low)
        self.assertFalse(line.sick_full_pay_days or line.sick_half_pay_days)
        self.assertAlmostEqual(self.slip_total(line, 'SICK_HALF_PAY'), 0.0, places=2)

    # ------------------------------------------------------------ leave year, half days, types
    def test_11_count_restarts_each_leave_year(self):
        self.leave(D(2038, 12, 1), 20)                      # leave year 2038 (ends 25 Dec 2038)
        self.leave(D(2038, 12, 26), 10)                     # leave year 2039 opens 26 Dec 2038
        self.assertSplit(self.split(D(2038, 11, 26), D(2038, 12, 25)), 15, 5)
        self.assertSplit(self.split(D(2038, 12, 26), D(2039, 1, 25)), 10, 0)

    def test_12_half_day_crossing_day_fifteen(self):
        self.leave(D(2039, 4, 1), 14)                       # 14 days
        self.leave(D(2039, 4, 15), 1, half=True)            # 14.5
        self.leave(D(2039, 4, 16), 1)                       # 14.5 -> 15.5: half full, half at half pay
        self.assertSplit(self.split(D(2039, 3, 26), D(2039, 4, 25)), 15, 0.5)

    def test_13_picked_type_does_not_decide_pay(self):
        self.leave(D(2039, 4, 1), 10, ltype=self.t_half)    # Half Pay type, but days 1-10
        self.leave(D(2039, 4, 11), 10, ltype=self.t_full)   # Full Pay type, but days 11-20
        self.assertSplit(self.split(D(2039, 3, 26), D(2039, 4, 25)), 15, 5)

    def test_14_old_plain_sick_type_counts_for_dubai(self):
        self.leave(D(2039, 4, 1), 10, ltype=self.t_legacy)
        self.leave(D(2039, 4, 11), 10)
        self.assertSplit(self.split(D(2039, 3, 26), D(2039, 4, 25)), 15, 5)

    def test_15_request_form_shows_its_split(self):
        self.leave(D(2039, 4, 1), 10)
        draft = self.leave(D(2039, 4, 20), 10, state='draft')
        self.assertEqual((draft.sick_full_pay_days, draft.sick_half_pay_days, draft.sick_beyond_days), (5, 5, 0))
        rejected = self.leave(D(2039, 5, 5), 3, state='rejected')
        self.assertEqual((rejected.sick_full_pay_days, rejected.sick_half_pay_days), (0, 0))

    # ------------------------------------------------------------ beyond day 45
    def test_16_beyond_45_needs_a_policy(self):
        self.leave(D(2039, 3, 1), 40)                       # days 1-40 (leave year 2039)
        self.leave(D(2039, 4, 26), 10)                      # days 41-50
        self.assertSplit(self.split(D(2039, 4, 26), D(2039, 5, 25)), 0, 5, 5)
        with self.assertRaisesRegex(UserError, 'beyond day 45'):
            self.calc(MAY)

    def test_17_beyond_45_unpaid(self):
        self.Params.set_param('om_hr_payroll.dubai_sick_beyond_policy', 'unpaid')
        self.leave(D(2039, 3, 1), 40)
        self.leave(D(2039, 4, 26), 10)
        line = self.calc(MAY)
        self.assertEqual(line.sick_beyond_days, 5)
        self.assertAlmostEqual(line.sick_deduction, 5 * 100 + 5 * 200, places=2)

    def test_18_beyond_45_paid_percentage(self):
        self.Params.set_param('om_hr_payroll.dubai_sick_beyond_policy', 'percent')
        self.Params.set_param('om_hr_payroll.dubai_sick_beyond_percent', 40)
        self.leave(D(2039, 3, 1), 40)
        self.leave(D(2039, 4, 26), 10)
        line = self.calc(MAY)
        self.assertAlmostEqual(line.sick_deduction, 5 * 100 + 5 * 200 * 0.6, places=2)

    # ------------------------------------------------------------ plain Payroll payslip
    def test_19_payslip_lop_days_exclude_sick(self):
        """A payslip generated straight from Payroll: the half-pay part is the Sick Leave
        Deduction line only, never also inside Loss of Pay (no double deduction)."""
        self.leave(D(2039, 4, 26), 20)
        contract = self.env['hr.contract'].search([('employee_id', '=', self.emp.id)])
        slip = self.env['hr.payslip'].create({
            'name': 'Sick test', 'employee_id': self.emp.id, 'contract_id': contract.id,
            'struct_id': contract.struct_id.id,
            'date_from': D(2039, 4, 26), 'date_to': D(2039, 5, 25),
            'worked_days_line_ids': [(0, 0, w) for w in self.env['hr.payslip'].get_worked_day_lines(
                contract, D(2039, 4, 26), D(2039, 5, 25))],
        })
        slip.compute_sheet()
        wd = {w.code: w.number_of_days for w in slip.worked_days_line_ids}
        self.assertEqual((wd.get('SICK_FULL_PAY_DAYS'), wd.get('SICK_HALF_PAY_DAYS')), (15, 5))
        absent = max(wd['WORK100'] - (wd.get('PRESENT', 0) + wd.get('LEAVE', 0) + 20 + wd.get('SUNDAY', 0)
                                      + wd.get('PH', 0)), 0)
        self.assertEqual(slip.lop_days, absent)
        sick = sum(slip.line_ids.filtered(lambda l: l.code == 'SICK_HALF_PAY').mapped('total'))
        lop = sum(slip.line_ids.filtered(lambda l: l.code == 'LOP').mapped('total'))
        self.assertAlmostEqual(sick, -500.0, places=2)
        self.assertAlmostEqual(lop, -200.0 * absent, places=2)

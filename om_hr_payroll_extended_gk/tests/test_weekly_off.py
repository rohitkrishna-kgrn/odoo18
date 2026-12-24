"""KGRN Leave and Weekly Off Payroll Calculation Policy (2026-12): weekly-off eligibility per
calendar week, sandwich leave, leave beyond the balance as Loss of Pay, country public
holidays, the monthly report, and the payroll figures they produce.

Test period: March 2039 leave month = Sat 26 Feb - Fri 25 Mar 2039 (28 days, Sundays 27 Feb,
6, 13, 20 Mar). Calendar weeks run Monday to Sunday:
    21 Feb - 27 Feb | 28 Feb - 6 Mar | 7 - 13 Mar | 14 - 20 Mar | 21 - 27 Mar
"""
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from unittest.mock import patch

from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from .common import CountryPayrollCase

D = date
P_FROM, P_TO = D(2039, 2, 26), D(2039, 3, 25)
MARCH = ('3', '2039')


@tagged('post_install', '-at_install', 'country_payroll', 'weekly_off')
class WeeklyOffCase(CountryPayrollCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.Policy = env['leave.weekoff.policy'].sudo()
        cls.Leave = env['leave.request'].sudo()
        cls.Holiday = env['public.holiday'].sudo()
        cls.Balance = env['leave.balance'].sudo()
        # live holidays on the test dates would change the results: none exist in 2039
        cls.Holiday.search([('date', '>=', D(2039, 1, 1)), ('date', '<=', D(2039, 12, 31))]).unlink()
        cls.pol_in = cls.Policy.search([('country', '=', 'india')]) or cls.Policy.create({'country': 'india'})
        cls.pol_ae = cls.Policy.search([('country', '=', 'dubai')]) or cls.Policy.create({'country': 'dubai'})
        defaults = dict(apply_in_payroll=False, weekly_off='sun', min_worked_days=3, worked_day_source='schedule',
                        holiday_counts_as_worked=True, sandwich_rule=True, excess_leave_to_lop=False)
        (cls.pol_in | cls.pol_ae).write(defaults)
        cls.t_casual = env.ref('leave_management_rk.leave_type_casual')
        cls.t_lop = env.ref('leave_management_rk.leave_type_lop')
        cls.t_annual = env.ref('leave_management_rk.leave_type_annual_dubai')
        cls.t_sick_full = env.ref('leave_management_rk.leave_type_sick_full_pay_dubai')
        # India: 28-day period, wage 28,000 -> 1,000 a day
        cls.emp = cls._employee('WO India', 'india', cls.co_in, wage=28000, basic_salary=15000)
        cls.user = cls.emp.user_id
        cls.emp_ae = cls._employee('WO Dubai', 'dubai', cls.co_ae, wage=5600, basic_salary=5600)

    # ------------------------------------------------------------ helpers
    def leave(self, start, end=None, ltype=None, half=False, user=None, **extra):
        vals = {
            'user_id': (user or self.user).id, 'leave_type_id': (ltype or self.t_casual).id,
            'start_date': start, 'end_date': start if half else (end or start), 'is_half_day': half,
            'state': 'approved', 'reason': 'test'}
        vals.update(extra)
        return self.Leave.create(vals)

    def holiday(self, day, country=False):
        return self.Holiday.create({'name': 'Test Holiday', 'date': day, 'country': country})

    def classify(self, policy=None, user=None, employee=None, date_from=P_FROM, date_to=P_TO, window=None):
        policy = policy or self.pol_in
        return policy.classify(user or self.user, employee or self.emp, date_from, date_to, window=window)

    def wo(self, res, day):
        info = res['days'][day]
        self.assertEqual(info['kind'], 'weekly_off', day)
        return info

    def calc(self, employee=None, month_year=MARCH):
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

    def worked(self, line, code):
        return sum(line.sudo().payslip_id.worked_days_line_ids.filtered(lambda w: w.code == code)
                   .mapped('number_of_days'))

    @contextmanager
    def no_mail(self):
        with patch.object(type(self.env['mail.mail']), 'send', lambda *a, **k: True):
            yield


class TestWeeklyOffEngine(WeeklyOffCase):

    def test_01_full_weeks_all_weekly_offs_paid(self):
        res = self.classify()
        s = res['summary']
        self.assertEqual((s['weekly_off_days'], s['weekly_off_paid'], s.get('weekly_off_unpaid', 0)), (4, 4, 0))
        self.assertEqual(s['working_days'], 24)
        self.assertEqual(s['worked_days'], 24)
        self.assertIn('worked 6 of 3', self.wo(res, D(2039, 3, 13))['reason'])

    def test_02_fewer_than_three_days_week_is_unpaid(self):
        """Paid leave Mon-Thu: only Fri and Sat worked -> Sunday 13 Mar unpaid."""
        self.leave(D(2039, 3, 7), D(2039, 3, 10))
        res = self.classify()
        info = self.wo(res, D(2039, 3, 13))
        self.assertFalse(info['weekoff_paid'])
        self.assertEqual(info['reason_code'], 'short_week')
        self.assertIn('worked 2 of 3', info['reason'])
        self.assertTrue(self.wo(res, D(2039, 3, 6))['weekoff_paid'])
        s = res['summary']
        self.assertEqual((s['weekly_off_paid'], s['weekly_off_unpaid'], s['weekly_off_short_week']), (3, 1, 1))
        self.assertEqual(s['paid_leave'], 4)

    def test_03_exactly_three_days_is_paid(self):
        self.leave(D(2039, 3, 7), D(2039, 3, 9))
        self.assertTrue(self.wo(self.classify(), D(2039, 3, 13))['weekoff_paid'])

    def test_04_sandwich_two_requests(self):
        """Leave on Saturday and on Monday (two requests) -> the Sunday between is unpaid."""
        self.leave(D(2039, 3, 12))
        self.leave(D(2039, 3, 14))
        info = self.wo(self.classify(), D(2039, 3, 13))
        self.assertEqual(info['reason_code'], 'sandwich')
        self.assertFalse(info['weekoff_paid'])
        self.assertIn('Sat 12 Mar', info['reason'])

    def test_05_sandwich_any_leave_type(self):
        """Sick, casual or LOP: irrespective of the type."""
        self.leave(D(2039, 3, 12), ltype=self.t_lop)
        self.leave(D(2039, 3, 14))
        self.assertEqual(self.wo(self.classify(), D(2039, 3, 13))['reason_code'], 'sandwich')

    def test_06_weekly_off_inside_paid_request_is_not_charged_twice(self):
        """One request Sat-Mon already charges Sunday to the balance (calendar days): paid,
        never an extra Loss of Pay day."""
        self.leave(D(2039, 3, 12), D(2039, 3, 14))
        info = self.wo(self.classify(), D(2039, 3, 13))
        self.assertEqual(info['reason_code'], 'leave_paid')
        self.assertTrue(info['weekoff_paid'])

    def test_07_weekly_off_inside_lop_request_is_unpaid(self):
        self.leave(D(2039, 3, 12), D(2039, 3, 14), ltype=self.t_lop)
        info = self.wo(self.classify(), D(2039, 3, 13))
        self.assertEqual(info['reason_code'], 'leave_unpaid')
        self.assertFalse(info['weekoff_paid'])

    def test_08_half_day_does_not_make_sandwich(self):
        self.leave(D(2039, 3, 12), half=True)
        self.leave(D(2039, 3, 14))
        self.assertTrue(self.wo(self.classify(), D(2039, 3, 13))['weekoff_paid'])

    def test_09_sandwich_switch_off(self):
        self.pol_in.sandwich_rule = False
        self.leave(D(2039, 3, 12))
        self.leave(D(2039, 3, 14))
        self.assertTrue(self.wo(self.classify(), D(2039, 3, 13))['weekoff_paid'])

    def test_10_public_holiday_counts_as_worked(self):
        """Leave Mon-Wed, holiday Thu, worked Fri + Sat: 2 worked + holiday = 3 -> paid;
        with the holiday not counted -> 2 -> unpaid. The holiday itself is never LOP."""
        self.leave(D(2039, 3, 7), D(2039, 3, 9))
        self.holiday(D(2039, 3, 10), 'india')
        res = self.classify()
        self.assertTrue(self.wo(res, D(2039, 3, 13))['weekoff_paid'])
        self.assertEqual(res['days'][D(2039, 3, 10)]['kind'], 'holiday')
        self.assertEqual(res['summary']['holidays'], 1)
        self.assertEqual(res['summary']['unpaid_leave'], 0)
        self.pol_in.holiday_counts_as_worked = False
        self.assertFalse(self.wo(self.classify(), D(2039, 3, 13))['weekoff_paid'])

    def test_11_holiday_next_to_weekend_is_stepped_over(self):
        """Leave Fri, holiday Sat, leave Mon -> Sunday is sandwiched."""
        self.leave(D(2039, 3, 11))
        self.holiday(D(2039, 3, 12), 'india')
        self.leave(D(2039, 3, 14))
        self.assertEqual(self.wo(self.classify(), D(2039, 3, 13))['reason_code'], 'sandwich')

    def test_12_country_holidays(self):
        """An India holiday is not a Dubai holiday; a holiday without country is both."""
        self.holiday(D(2039, 3, 9), 'india')
        self.holiday(D(2039, 3, 16))
        res_in = self.classify()
        res_ae = self.classify(self.pol_ae, self.emp_ae.user_id, self.emp_ae)
        self.assertEqual(res_in['days'][D(2039, 3, 9)]['kind'], 'holiday')
        self.assertEqual(res_ae['days'][D(2039, 3, 9)]['kind'], 'working')
        self.assertEqual(res_ae['days'][D(2039, 3, 16)]['kind'], 'holiday')
        self.assertEqual(set(self.Holiday._dates_for('dubai', P_FROM, P_TO)), {D(2039, 3, 16)})

    def test_13_week_crossing_period_start(self):
        """Leave Mon 21 - Thu 24 Feb (previous leave month) still makes Sunday 27 Feb, in
        this leave month, unpaid: the week is judged whole."""
        self.leave(D(2039, 2, 21), D(2039, 2, 24))
        res = self.classify()
        self.assertFalse(self.wo(res, D(2039, 2, 27))['weekoff_paid'])
        self.assertEqual(res['summary']['paid_leave'], 0)       # the leave is not in this period

    def test_14_week_crossing_period_end(self):
        """Leave Mon 21 - Thu 24 Mar: Sunday 27 Mar belongs to the April leave month."""
        self.leave(D(2039, 3, 21), D(2039, 3, 24))
        self.assertEqual(self.classify()['summary'].get('weekly_off_unpaid', 0), 0)
        april = self.classify(date_from=D(2039, 3, 26), date_to=D(2039, 4, 25))
        self.assertFalse(self.wo(april, D(2039, 3, 27))['weekoff_paid'])

    def test_15_strict_attendance(self):
        """Attendance source: no check-in -> nothing worked -> every weekly off unpaid; three
        check-ins Mon-Wed 7-9 Mar -> Sunday 13 Mar paid. Absent days are shown, not LOP."""
        self.pol_in.worked_day_source = 'attendance'
        res = self.classify()
        self.assertEqual(res['summary'].get('weekly_off_paid', 0), 0)
        self.assertEqual(res['summary']['absent_days'], 24)
        self.assertEqual(res['summary'].get('unpaid_leave', 0), 0)
        Att = self.env['hr.attendance'].sudo()
        for day in (7, 8, 9):
            Att.create({'employee_id': self.emp.id, 'check_in': datetime(2039, 3, day, 5, 0),
                        'check_out': datetime(2039, 3, day, 13, 0),
                        'in_latitude': 25.2, 'in_longitude': 55.3})
        res = self.classify()
        self.assertTrue(self.wo(res, D(2039, 3, 13))['weekoff_paid'])
        self.assertFalse(self.wo(res, D(2039, 3, 6))['weekoff_paid'])

    def test_16_joiner_partial_week(self):
        """Joining Fri 11 Mar: only Fri + Sat in that week, both worked -> Sunday paid; the
        days before joining are outside and never weekly offs."""
        res = self.classify(window=(D(2039, 3, 11), None))
        self.assertTrue(self.wo(res, D(2039, 3, 13))['weekoff_paid'])
        self.assertEqual(res['days'][D(2039, 3, 6)]['kind'], 'outside')
        self.assertEqual(res['summary']['outside_days'], 13)
        self.assertEqual(res['summary']['weekly_off_days'], 2)

    def test_17_saturday_and_sunday_weekly_off(self):
        self.pol_in.weekly_off = 'sat_sun'
        self.leave(D(2039, 3, 11))
        self.leave(D(2039, 3, 14))
        res = self.classify()
        self.assertEqual(res['summary']['weekly_off_days'], 8)
        self.assertEqual(self.wo(res, D(2039, 3, 12))['reason_code'], 'sandwich')
        self.assertEqual(self.wo(res, D(2039, 3, 13))['reason_code'], 'sandwich')

    def test_18_payroll_switch(self):
        self.assertIsNone(self.Policy.payroll_weekly_off(self.user, self.emp, P_FROM, P_TO))
        self.pol_in.apply_in_payroll = True
        res = self.Policy.payroll_weekly_off(self.user, self.emp, P_FROM, P_TO)
        self.assertEqual(len(res['paid_dates']), 4)
        # the Dubai policy is separate
        self.assertIsNone(self.Policy.payroll_weekly_off(self.emp_ae.user_id, self.emp_ae, P_FROM, P_TO))

    def test_19_minimum_days_validated(self):
        with self.assertRaises(ValidationError):
            self.pol_in.min_worked_days = 7


class TestExcessLeaveToLop(WeeklyOffCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.anchor = D(2039, 3, 1)

    def balance(self, value, ltype=None, user=None):
        user = user or self.user
        ltype = ltype or self.t_casual
        row = self.Balance.search([('user_id', '=', user.id), ('leave_type_id', '=', ltype.id),
                                   ('date', '=', self.anchor)])
        if row:
            row.balance = value
            return row
        return self.Balance.create({'user_id': user.id, 'leave_type_id': ltype.id, 'date': self.anchor,
                                    'balance': value})

    def approve(self, req):
        req.state = 'manager_approved'
        wiz = self.env['leave.approval.wizard'].sudo().create({'leave_id': req.id})
        wiz.action_approve()
        return req

    def test_01_refused_when_policy_off(self):
        self.balance(2)
        req = self.leave(D(2039, 3, 7), D(2039, 3, 11), state='manager_approved')
        with self.assertRaisesRegex(UserError, 'Insufficient leave balance'):
            self.approve(req)

    def test_02_excess_split_at_approval_and_refunded_on_cancel(self):
        self.pol_in.excess_leave_to_lop = True
        bal = self.balance(2)
        req = self.approve(self.leave(D(2039, 3, 7), D(2039, 3, 11), state='manager_approved'))
        self.assertEqual(req.state, 'approved')
        self.assertEqual(req.lop_excess_days, 3)
        self.assertEqual(bal.balance, 0)
        units = req._paid_unpaid_units()
        self.assertEqual([(u[1], u[2]) for u in units], [(1, 0), (1, 0), (0, 1), (0, 1), (0, 1)])
        day_map = self.Leave._day_map(self.user, P_FROM, P_TO)
        self.assertEqual(day_map[D(2039, 3, 9)]['unpaid'], 1)
        self.assertEqual(day_map[D(2039, 3, 8)]['paid'], 1)
        hr = self.payroll_admin
        hr.groups_id |= self.env.ref('leave_management_rk.group_hr_manager')
        req.with_user(hr).action_cancel_approved()
        self.assertEqual(bal.balance, 2)               # only what was taken comes back
        self.assertEqual(req.lop_excess_days, 0)

    def test_03_zero_balance_all_lop(self):
        self.pol_in.excess_leave_to_lop = True
        bal = self.balance(0)
        req = self.approve(self.leave(D(2039, 3, 7), D(2039, 3, 8), state='manager_approved'))
        self.assertEqual((req.lop_excess_days, bal.balance), (2, 0))

    def test_04_submission_allowed_with_note(self):
        self.pol_in.excess_leave_to_lop = True
        self.balance(1)
        req = self.leave(D(2039, 3, 7), D(2039, 3, 9), state='draft')
        self.assertEqual(req.excess_preview_days, 2)
        with self.no_mail():
            req.action_request()
        self.assertIn(req.state, ('waiting_manager', 'manager_approved'))
        self.assertTrue(any('Loss of Pay' in (m.body or '') for m in req.message_ids))

    def test_05_submission_refused_when_policy_off(self):
        self.balance(1)
        req = self.leave(D(2039, 3, 7), D(2039, 3, 9), state='draft')
        self.assertEqual(req.excess_preview_days, 0)
        with self.no_mail(), self.assertRaisesRegex(UserError, 'Insufficient leave balance'):
            req.action_request()

    def test_07_employee_without_email_can_submit_beyond_balance(self):
        """The 'will be Loss of Pay' note is a log note: an employee user with no email
        address must still be able to submit (message_post would refuse the author)."""
        self.pol_in.excess_leave_to_lop = True
        self.balance(1)
        self.user.partner_id.email = False
        self.user.groups_id |= self.env.ref('leave_management_rk.group_leave_user')
        req = self.leave(D(2039, 3, 7), D(2039, 3, 9), state='draft').with_user(self.user)
        with self.no_mail():
            req.action_request()
        self.assertIn(req.state, ('waiting_manager', 'manager_approved'))
        req = req.sudo()
        req.state = 'manager_approved'
        wiz = self.env['leave.approval.wizard'].sudo().create({'leave_id': req.id})
        wiz.action_approve()
        self.assertEqual(req.lop_excess_days, 2)
        self.assertTrue(any('Loss of Pay' in (m.body or '') for m in req.message_ids))

    def test_06_dubai_sick_and_lop_types_never_split(self):
        self.pol_ae.excess_leave_to_lop = True
        self.pol_in.excess_leave_to_lop = True
        sick = self.leave(D(2039, 3, 7), ltype=self.t_sick_full, user=self.emp_ae.user_id, state='draft')
        self.assertFalse(sick._excess_to_lop_allowed())
        lop = self.leave(D(2039, 3, 7), ltype=self.t_lop, state='draft')
        self.assertFalse(lop._excess_to_lop_allowed())
        annual = self.leave(D(2039, 3, 7), ltype=self.t_annual, user=self.emp_ae.user_id, state='draft')
        self.assertTrue(annual._excess_to_lop_allowed())


class TestWeeklyOffPayroll(WeeklyOffCase):
    """Country Payroll with the real Payroll worked days (leave + attendance)."""

    def test_01_sandwich_is_one_lop_day(self):
        self.pol_in.apply_in_payroll = True
        self.leave(D(2039, 3, 12))
        self.leave(D(2039, 3, 14))
        line = self.calc()
        self.assertEqual(line.unpaid_weekly_off_days, 1)
        self.assertEqual(line.sandwich_days, 1)
        self.assertEqual(line.weekly_off_days, 3)
        self.assertEqual(line.lop_days, 1)
        self.assertAlmostEqual(line.lop_amount, 1000.0, places=2)
        self.assertEqual(self.worked(line, 'SUNDAY'), 3)
        self.assertEqual(self.worked(line, 'WEEKOFF_UNPAID'), 1)
        self.assertIn('13 Mar: Unpaid: sandwich leave', line.weekly_off_detail)

    def test_02_rules_off_every_sunday_paid(self):
        self.leave(D(2039, 3, 12))
        self.leave(D(2039, 3, 14))
        line = self.calc()
        self.assertEqual((line.unpaid_weekly_off_days, line.weekly_off_days, line.lop_days), (0, 4, 0))
        self.assertFalse(line.weekly_off_detail)

    def test_03_short_week(self):
        self.pol_in.apply_in_payroll = True
        self.leave(D(2039, 3, 7), D(2039, 3, 10))
        line = self.calc()
        self.assertEqual((line.paid_leave_days, line.unpaid_weekly_off_days, line.lop_days), (4, 1, 1))

    def test_04_lop_leave_over_weekend_never_counted_twice(self):
        """LOP leave Sat-Mon: Sat + Mon are unpaid leave, Sunday is one unpaid weekly off:
        3 LOP days for 3 calendar days."""
        self.pol_in.apply_in_payroll = True
        self.leave(D(2039, 3, 12), D(2039, 3, 14), ltype=self.t_lop)
        line = self.calc()
        self.assertEqual((line.unpaid_leave_days, line.unpaid_weekly_off_days, line.lop_days), (2, 1, 3))
        self.assertAlmostEqual(line.lop_amount, 3000.0, places=2)

    def test_05_lop_leave_over_weekend_rules_off(self):
        self.leave(D(2039, 3, 12), D(2039, 3, 14), ltype=self.t_lop)
        line = self.calc()
        self.assertEqual((line.unpaid_leave_days, line.unpaid_weekly_off_days, line.lop_days), (2, 0, 2))

    def test_06_leave_beyond_balance_is_lop(self):
        """3 of 5 days beyond the balance: 3 LOP days, also with the weekly-off rules off."""
        self.leave(D(2039, 3, 7), D(2039, 3, 11), lop_excess_days=3)
        line = self.calc()
        self.assertEqual((line.paid_leave_days, line.unpaid_leave_days, line.lop_days), (2, 3, 3))

    def test_07_beyond_balance_plus_short_week(self):
        """Same leave with the rules on: only Saturday worked that week -> Sunday unpaid too."""
        self.pol_in.apply_in_payroll = True
        self.leave(D(2039, 3, 7), D(2039, 3, 11), lop_excess_days=3)
        line = self.calc()
        self.assertEqual((line.unpaid_leave_days, line.unpaid_weekly_off_days, line.lop_days), (3, 1, 4))

    def test_08_public_holiday_never_lop(self):
        self.pol_in.apply_in_payroll = True
        self.holiday(D(2039, 3, 9), 'india')
        self.holiday(D(2039, 3, 16), 'dubai')
        line = self.calc()
        self.assertEqual((line.public_holidays, line.lop_days), (1, 0))

    def test_09_dubai_unaffected_by_india_policy(self):
        self.pol_in.apply_in_payroll = True
        u = self.emp_ae.user_id
        self.leave(D(2039, 3, 12), ltype=self.t_annual, user=u)
        self.leave(D(2039, 3, 14), ltype=self.t_annual, user=u)
        line = self.calc(self.emp_ae)
        self.assertEqual((line.unpaid_weekly_off_days, line.weekly_off_days, line.lop_days), (0, 4, 0))

    def test_10_payslip_lop_line_matches(self):
        """The payslip's own LOP figure (om_hr_payroll) counts the unpaid weekly off too."""
        self.pol_in.apply_in_payroll = True
        self.leave(D(2039, 3, 12))
        self.leave(D(2039, 3, 14))
        line = self.calc()
        slip = line.sudo().payslip_id
        self.assertEqual(slip.lop_days, 1)
        lop = sum(slip.line_ids.filtered(lambda l: l.code == 'LOP').mapped('total'))
        self.assertAlmostEqual(lop, -1000.0, places=2)


class TestWeeklyOffReport(WeeklyOffCase):

    def test_01_monthly_report_row_and_days(self):
        self.leave(D(2039, 3, 12))
        self.leave(D(2039, 3, 14))
        self.leave(D(2039, 3, 21), ltype=self.t_lop)
        self.holiday(D(2039, 3, 9), 'india')
        rows = self.env['leave.weekoff.report'].generate(D(2039, 3, 1), self.emp)
        self.assertEqual(len(rows), 1)
        r = rows
        self.assertEqual((r.weekly_off_days, r.weekly_off_paid, r.weekly_off_unpaid, r.weekly_off_sandwich),
                         (4, 3, 1, 1))
        self.assertEqual((r.paid_leave, r.unpaid_leave, r.holidays), (2, 1, 1))
        self.assertEqual(r.total_lop, 2)
        self.assertEqual(len(r.day_ids), 28)
        sunday = r.day_ids.filtered(lambda d: d.date == D(2039, 3, 13))
        self.assertEqual((sunday.status, sunday.lop), ('Unpaid weekly off', 1))
        self.assertIn('sandwich', sunday.reason)
        # generating again replaces the row
        rows2 = self.env['leave.weekoff.report'].generate(D(2039, 3, 1), self.emp)
        self.assertFalse(r.exists())
        self.assertEqual(len(rows2), 1)

    def test_02_wizard_screen_and_excel(self):
        self.leave(D(2039, 3, 12))
        self.leave(D(2039, 3, 14))
        wiz = self.env['leave.weekoff.report.wizard'].create({
            'month': '3', 'year': 2039, 'country': 'india', 'employee_ids': [(6, 0, self.emp.ids)]})
        self.assertEqual(wiz.period_label, 'March 2039 (26 Feb - 25 Mar)')
        act = wiz.action_generate()
        self.assertEqual(act['res_model'], 'leave.weekoff.report')
        act = wiz.action_download_xlsx()
        self.assertEqual(act['type'], 'ir.actions.act_url')
        self.assertTrue(wiz.file_data)
        self.assertTrue(wiz.file_name.endswith('2039_03.xlsx'))

    def test_03_hr_manager_can_use_it(self):
        hr = self.payroll_admin
        hr.groups_id |= self.env.ref('leave_management_rk.group_hr_manager')
        wiz = self.env['leave.weekoff.report.wizard'].with_user(hr).create({
            'month': '3', 'year': 2039, 'country': 'india', 'employee_ids': [(6, 0, self.emp.ids)]})
        wiz.action_generate()
        self.assertTrue(self.env['leave.weekoff.report'].with_user(hr).search([('employee_id', '=', self.emp.id)]))
        self.env['leave.weekoff.policy'].with_user(hr).search([('country', '=', 'india')]).apply_in_payroll = True


class TestRefusedLeaveLop(WeeklyOffCase):
    """Rejected leave + no check-in that day = Loss of Pay (policy 'Refused Leave Not Attended
    Becomes LOP', on by default); only in leave months with attendance recorded."""

    def attend(self, *days, employee=None):
        Att = self.env['hr.attendance'].sudo()
        # newest first: the timesheet guard only looks at earlier check-ins
        for day in sorted(days, reverse=True):
            Att.create({'employee_id': (employee or self.emp).id,
                        'check_in': datetime(day.year, day.month, day.day, 4, 30),
                        'check_out': datetime(day.year, day.month, day.day, 13, 0),
                        'in_latitude': 25.2, 'in_longitude': 55.3})

    def setUp(self):
        super().setUp()
        self.pol_in.refused_leave_lop = True

    def details(self, line, treatment):
        return line.leave_detail_ids.filtered(lambda d: d.treatment == treatment)

    def test_01_refused_and_absent_is_lop(self):
        self.attend(D(2039, 3, 16))                     # attendance is recorded this month
        self.leave(D(2039, 3, 7), D(2039, 3, 8), state='rejected')
        res = self.classify()
        self.assertEqual(res['days'][D(2039, 3, 7)]['unpaid_leave'], 1)
        self.assertEqual(res['days'][D(2039, 3, 7)]['leave_name'], 'Rejected leave - not attended')
        line = self.calc()
        self.assertEqual((line.unpaid_leave_days, line.lop_days), (2, 2))
        self.assertAlmostEqual(line.lop_amount, 2000.0, places=2)
        self.assertEqual(self.details(line, 'refused_absent').days_in_period, 2)

    def test_02_attended_day_is_not_lop(self):
        self.attend(D(2039, 3, 8), D(2039, 3, 16))
        self.leave(D(2039, 3, 7), D(2039, 3, 8), state='rejected')
        line = self.calc()
        self.assertEqual((line.unpaid_leave_days, line.lop_days), (1, 1))

    def test_03_no_attendance_that_month_warns_instead(self):
        self.leave(D(2039, 3, 7), D(2039, 3, 8), state='rejected')
        self.assertEqual(self.classify()['days'][D(2039, 3, 7)]['unpaid_leave'], 0)
        line = self.calc()
        self.assertEqual((line.unpaid_leave_days, line.lop_days), (0, 0))
        self.assertEqual(self.details(line, 'refused_unrecorded').days_in_period, 2)
        line._validate()
        self.assertIn('no attendance recorded', line.validation_message)

    def test_04_switch_off(self):
        self.pol_in.refused_leave_lop = False
        self.attend(D(2039, 3, 16))
        self.leave(D(2039, 3, 7), D(2039, 3, 8), state='rejected')
        line = self.calc()
        self.assertEqual((line.unpaid_leave_days, line.lop_days), (0, 0))
        self.assertFalse(line.leave_detail_ids.filtered(lambda d: d.treatment.startswith('refused')))

    def test_05_refused_then_approved_counts_once(self):
        """Rejected, then requested again and approved: the approved leave wins, no LOP."""
        self.attend(D(2039, 3, 16))
        self.leave(D(2039, 3, 7), D(2039, 3, 8), state='rejected')
        self.leave(D(2039, 3, 7), D(2039, 3, 8))
        line = self.calc()
        self.assertEqual((line.paid_leave_days, line.unpaid_leave_days, line.lop_days), (2, 0, 0))

    def test_06_half_day(self):
        self.attend(D(2039, 3, 16))
        self.leave(D(2039, 3, 7), half=True, state='rejected')
        line = self.calc()
        self.assertEqual(line.lop_days, 0.5)

    def test_07_sunday_and_holiday_inside_refused_range_not_counted(self):
        """Rejected Fri 11 - Tue 15 Mar with a holiday on Mon 14: Fri, Sat, Tue = 3 LOP days."""
        self.attend(D(2039, 3, 21))
        self.holiday(D(2039, 3, 14), 'india')
        self.leave(D(2039, 3, 11), D(2039, 3, 15), state='rejected')
        line = self.calc()
        self.assertEqual(line.unpaid_leave_days, 3)

    def test_08_with_weekly_off_rules_short_week(self):
        """Rules on: rejected + absent Mon-Thu leaves 2 worked days -> Sunday unpaid too."""
        self.pol_in.apply_in_payroll = True
        self.attend(D(2039, 3, 11), D(2039, 3, 12))
        self.leave(D(2039, 3, 7), D(2039, 3, 10), state='rejected')
        line = self.calc()
        self.assertEqual((line.unpaid_leave_days, line.unpaid_weekly_off_days, line.lop_days), (4, 1, 5))

    def test_09_other_country_policy_is_separate(self):
        self.pol_in.refused_leave_lop = False
        self.pol_ae.refused_leave_lop = True
        u = self.emp_ae.user_id
        self.attend(D(2039, 3, 16), employee=self.emp_ae)
        self.leave(D(2039, 3, 7), ltype=self.t_annual, user=u, state='rejected')
        line = self.calc(self.emp_ae)
        self.assertEqual(line.lop_days, 1)


class TestEsiTerm(WeeklyOffCase):
    """ESI terms (contribution periods) April - September and October - March, by payroll month:
    once the salary after LOP is within 21,000 in a month, ESI continues every month until the
    end of that term, whatever the salary; the next term starts afresh."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.emp_esi = cls._employee('ESI Term India', 'india', cls.co_in, wage=22000, basic_salary=0,
                                    epf_amount=1.0, esi_amount=1.0)

    def month(self, m, y='2039', lop_days=0):
        if lop_days:
            first = self.Batch.new({'month': m, 'year': y})
            self.leave(first.date_from + timedelta(days=1), first.date_from + timedelta(days=lop_days),
                       ltype=self.t_lop, user=self.emp_esi.user_id)
        return self.calc(self.emp_esi, (m, y))

    def test_01_starts_mid_term_and_continues_to_september(self):
        june = self.month('6')                                  # 22,000: above the limit, no history
        self.assertEqual((june.esi_covered, june.esi), (False, 0))
        self.assertIn('Not covered', june.esi_status)
        july = self.month('7', lop_days=3)                      # 22,000 - 3 days = 19,800
        self.assertTrue(july.esi_covered)
        self.assertAlmostEqual(july.esi_wage, 19800.0, places=2)
        self.assertEqual((july.esi, july.esi_employer), (149, 644))
        self.assertIn('Covered: salary after LOP 19,800.00', july.esi_status)
        for m in ('8', '9'):                                    # back to 22,000: ESI continues
            line = self.month(m)
            self.assertTrue(line.esi_covered, m)
            self.assertEqual((line.esi_wage, line.esi, line.esi_employer), (22000, 165, 715), m)
            self.assertIn('Continued: covered since July 2039', line.esi_status)
            self.assertIn('Apr - Sep 2039', line.esi_status)
            self.assertAlmostEqual(line.net, line.gross - line.total_deductions, places=2)
        october = self.month('10')                              # new term Oct - Mar: decided afresh
        self.assertEqual((october.esi_covered, october.esi), (False, 0))

    def test_02_october_term_crosses_the_year(self):
        self.month('11', lop_days=3)                            # Nov 2039: covered
        jan = self.month('1', y='2040')
        self.assertTrue(jan.esi_covered)
        self.assertIn('Oct 2039 - Mar 2040', jan.esi_status)
        self.assertFalse(self.month('4', y='2040').esi_covered)

    def test_03_cancelled_earlier_month_does_not_count(self):
        july = self.month('7', lop_days=3)
        self.assertTrue(july.esi_covered)
        july.batch_id.sudo()._system_write({'state': 'cancel'})
        self.assertFalse(self.month('8').esi_covered)

    def test_04_never_overrides(self):
        self.month('7', lop_days=3)
        self.emp_esi.contract_ids.with_context(payroll_no_line_sync=True).esi_applicable = 'no'
        aug = self.month('8')
        self.assertEqual((aug.esi_covered, aug.esi), (False, 0))
        self.assertIn('Not applicable', aug.esi_status)

    def test_05_within_limit_every_month(self):
        self.emp_esi.contract_ids.with_context(payroll_no_line_sync=True).wage = 20000
        for m in ('7', '8'):
            line = self.month(m)
            self.assertTrue(line.esi_covered)
            self.assertIn('Covered: salary after LOP 20,000.00', line.esi_status)


# Sample salary sheet (8 employees): wage, Basic after LOP, Gross after LOP, ESI flag 'E' (the
# contract carries ESI), specials (Birthday Allowance), then the sheet's PF wage, employee PF,
# employer EPS, employer EPF, employee ESI, employer ESI and Net Pay. EDLI / Admin charges were
# dropped on 2026-12-05, and ESI never applies above 21,000 after LOP: the sheet's ESI on D
# (43,330) and G (33,642) is therefore 0 here, and their net is higher by that ESI.
SAMPLE = [
    ('A', 22000, 12349, 20582, True, 0, 14408, 1729, 1201, 528, 155, 669, 18698),
    ('B', 71200, 41342, 68904, False, 4000, 25000, 3000, 2083, 917, 0, 0, 69904),
    ('C', 30000, 18000, 30000, False, 0, 21000, 2520, 1750, 770, 0, 0, 27480),
    ('D', 58400, 24930, 43330, True, 0, 25000, 3000, 2083, 917, 0, 0, 40330),
    ('E', 55400, 21542, 37530, False, 0, 25000, 3000, 2083, 917, 0, 0, 34530),
    ('F', 35715, 16591, 27652, False, 4000, 19357, 2323, 1613, 710, 0, 0, 29329),
    ('G', 41715, 20185, 33642, True, 0, 23550, 2826, 1962, 864, 0, 0, 30816),
    ('H', 41467, 8829, 14715, True, 0, 10301, 1236, 859, 378, 111, 479, 13368),
]


@tagged('post_install', '-at_install', 'country_payroll', 'sample_sheet')
class TestSampleSalarySheet(CountryPayrollCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.emp_s = cls._employee('Sample India', 'india', cls.co_in, wage=30000, basic_salary=18000,
                                  epf_amount=1.0, esi_amount=1.0)

    def line(self):
        batch = self._calculated(self.cfg_in)
        line = self._line(batch, self.emp_s)
        self.assertTrue(line.pf_esi_applies)
        return line.sudo()

    def formula(self, line, wage, basic_al, gross, esi_flag):
        line._system_write({'contract_wage': wage, 'contract_epf': 1.0, 'contract_esi': 1.0})
        line.contract_id.with_context(payroll_no_line_sync=True).esi_applicable = 'auto' if esi_flag else 'no'
        return line._pf_esi_formula({'lop_amount': wage - gross, 'overtime_amount': 0.0,
                                     'other_earnings': 0.0, 'basic': basic_al})

    def test_01_sheet_reproduced_to_the_rupee(self):
        self.cfg_in.sudo().pf_wage_from_basic = True
        line = self.line()
        for (name, wage, basic_al, gross, esi_flag, specials, pf_wage, epf, eps, er_epf,
             esi, esi_er, net) in SAMPLE:
            r = self.formula(line, wage, basic_al, gross, esi_flag)
            got = (r['pf_wage'], r['epf'], r['pf_employer_eps'], r['pf_employer_epf'],
                   r['esi'], r['esi_employer'], gross + specials - r['epf'] - r['esi'])
            self.assertEqual(got, (pf_wage, epf, eps, er_epf, esi, esi_er, net), name)
            self.assertNotIn('pf_edli', r)
            self.assertNotIn('pf_admin', r)

    def test_02_defaults_keep_current_rules(self):
        """Without the new options: PF wage = the Basic Salary (up to 25,000), ESI only within the 21,000 limit."""
        line = self.line()
        line._system_write({'contract_wage': 58400, 'contract_epf': 1.0, 'contract_esi': 1.0})
        self.assertEqual(line.contract_id.esi_applicable, 'auto')
        r = line._pf_esi_formula({'lop_amount': 58400 - 43330, 'overtime_amount': 0.0, 'other_earnings': 0.0,
                                  'basic': 24930})
        self.assertEqual((r['pf_wage'], r['epf'], r['esi']), (24930, 2992, 0))
        line._system_write({'contract_wage': 20000})
        r = line._pf_esi_formula({'lop_amount': 0.0, 'overtime_amount': 0.0, 'other_earnings': 0.0, 'basic': 0})
        self.assertEqual(r['esi'], 150)

    def test_03_esi_never(self):
        line = self.line()
        line._system_write({'contract_wage': 20000, 'contract_esi': 1.0})
        line.contract_id.with_context(payroll_no_line_sync=True).esi_applicable = 'no'
        r = line._pf_esi_formula({'lop_amount': 0.0, 'overtime_amount': 0.0, 'other_earnings': 0.0, 'basic': 0})
        self.assertEqual(r['esi'], 0)

    def test_04_employer_figures_stored_on_line(self):
        line = self.line()
        line.write({'pf_esi_entry': 'formula'})
        line.with_user(self.officer_in).action_recalculate_line()
        self.assertTrue(line.pf_wage)
        self.assertEqual(line.pf_employer_eps + line.pf_employer_epf,
                         self.env['payroll.country.line']._round_rupee(line.pf_wage * 0.12, 'up'))
        self.assertNotIn('pf_edli', line._fields)
        self.assertNotIn('pf_admin', line._fields)

    def test_05_esi_limit_is_on_salary_after_lop(self):
        """ESI only when the salary after LOP is within 21,000: a 22,000 wage with 2,000 LOP is
        covered that month, the same wage without LOP is not; 21,000 exactly is covered."""
        line = self.line()
        line._system_write({'contract_esi': 1.0})
        amounts = {'overtime_amount': 0.0, 'other_earnings': 0.0, 'basic': 0}
        line._system_write({'contract_wage': 22000})
        r = line._pf_esi_formula(dict(amounts, lop_amount=2000.0))
        self.assertEqual((r['esi_wage'], r['esi'], r['esi_employer']), (20000, 150, 650))
        r = line._pf_esi_formula(dict(amounts, lop_amount=0.0))
        self.assertEqual((r['esi'], r['esi_employer']), (0, 0))
        line._system_write({'contract_wage': 21000})
        self.assertEqual(line._pf_esi_formula(dict(amounts, lop_amount=0.0))['esi'], 158)
        # other earnings count: 20,000 + 1,500 other earnings = 21,500 -> not covered
        line._system_write({'contract_wage': 20000})
        r = line._pf_esi_formula(dict(amounts, lop_amount=0.0, other_earnings=1500.0))
        self.assertEqual(r['esi'], 0)
        self.assertEqual([k for k, _v in self.env['hr.contract']._fields['esi_applicable'].selection],
                         ['auto', 'no'])

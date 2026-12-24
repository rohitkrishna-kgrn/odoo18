"""Dubai Annual Leave: 30 days per joining-date cycle (client requirement 2026-11-30).

2 days every leave month of the employee's 12-month cycle counted from their DOJ, plus
1 more in each even month (2, 4 ... 12): 2, 3, 2, 3 ... = 30. Never more than 30 in one
cycle; the cycle restarts from zero on every DOJ anniversary (unused days lapse).
Leave months run 26th - 25th; the DOJ's own leave month is month 1."""
import importlib.util
import os
from datetime import date, timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError
from odoo.modules.module import get_module_path
from odoo.tests import tagged

from odoo.addons.leave_management_rk.models.leave_period import shift_leave_month

from .common import CountryPayrollCase

D = date
SCHEDULE = [2, 3, 2, 3, 2, 3, 2, 3, 2, 3, 2, 3]
MAY = ('5', '2039')     # 26 Apr 2039 - 25 May 2039


def on(day):
    """Run as if today were ``day`` (the cron, approvals and projections read today)."""
    return patch.object(fields.Date, 'today', return_value=day)


@tagged('post_install', '-at_install', 'country_payroll', 'dubai_annual')
class TestDubaiAnnualLeave(CountryPayrollCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        # these tests read leave pay through the real engine with no attendance recorded: the
        # days that are neither leave nor attended are not what is tested here
        (cls.cfg_ae | cls.cfg_in).absent_is_lop = False
        cls.Balance = env['leave.balance'].sudo()
        cls.Leave = env['leave.request'].sudo()
        cls.annual = env.ref('leave_management_rk.leave_type_annual_dubai')
        cls.casual = env.ref('leave_management_rk.leave_type_casual')
        cls.sick_full = env.ref('leave_management_rk.leave_type_sick_full_pay_dubai')
        cls.emp = cls._dubai('PC Annual Dubai', D(2039, 1, 15))
        cls.user = cls.emp.user_id

    @classmethod
    def _dubai(cls, name, doj, **kw):
        emp = cls._employee(name, 'dubai', cls.co_ae, wage=6000, basic_salary=6000, **kw)
        emp.sudo().doj = doj
        return emp

    # ------------------------------------------------------------ helpers
    def run_months(self, first_anchor, count, user=None):
        """Monthly cron for ``count`` leave months from ``first_anchor``."""
        user = user or self.user
        for i in range(count):
            anchor = shift_leave_month(first_anchor, i)
            with on(anchor.replace(day=10)):
                self.Balance._apply_period_accrual(anchor, users=user)

    def bal(self, anchor, user=None, lt=None):
        rows = self.Balance.search([('user_id', '=', (user or self.user).id),
                                    ('leave_type_id', '=', (lt or self.annual).id),
                                    ('date', '=', anchor)])
        self.assertLessEqual(len(rows), 1, "duplicate balance rows for %s" % anchor)
        return rows.balance if rows else None

    def series(self, first_anchor, count, user=None, lt=None):
        return [self.bal(shift_leave_month(first_anchor, i), user, lt) for i in range(count)]

    @staticmethod
    def credits(series, opening=0.0):
        out, prev = [], opening
        for v in series:
            out.append(v - prev)
            prev = v
        return out

    def request(self, start, days, state='manager_approved', half=False, user=None):
        end = start if half else start + timedelta(days=days - 1)
        return self.Leave.create({
            'user_id': (user or self.user).id, 'leave_type_id': self.annual.id,
            'start_date': start, 'end_date': end, 'is_half_day': half, 'state': state,
            'reason': 'test'})

    def approve(self, req):
        wiz = self.env['leave.approval.wizard'].sudo().with_context(
            default_leave_id=req.id).create({'leave_id': req.id})
        wiz.action_approve()
        self.assertEqual(req.state, 'approved')

    # ------------------------------------------------------------ 1-2: the 30-day schedule
    def test_01_mid_month_doj_twelve_months_is_30(self):
        """DOJ 15 Jan: months 1 (2), 2 (3), 6 (3), 12 (3), total 30."""
        self.run_months(D(2039, 1, 1), 12)
        credits = self.credits(self.series(D(2039, 1, 1), 12))
        self.assertEqual(credits, SCHEDULE)
        self.assertEqual((credits[0], credits[1], credits[5], credits[11]), (2, 3, 3, 3))
        self.assertEqual(self.bal(D(2039, 12, 1)), 30)
        # nothing before the DOJ's leave month
        self.assertIsNone(self.bal(D(2038, 12, 1)))

    def test_02_anniversary_starts_new_cycle_and_unused_lapses(self):
        self.run_months(D(2039, 1, 1), 14)
        self.assertEqual(self.bal(D(2039, 12, 1)), 30)
        self.assertEqual(self.bal(D(2040, 1, 1)), 2, "anniversary: unused 30 lapse, month 1 = 2")
        self.assertEqual(self.bal(D(2040, 2, 1)), 5)
        self.assertEqual(self.Balance._doj_cycle_start(self.user, D(2040, 1, 1)), D(2040, 1, 1))

    # ------------------------------------------------------------ 3-5: joining dates
    def test_03_month_end_doj(self):
        """DOJ 31 Jan: its leave month is February (26 Jan - 25 Feb); 28 Feb / 31 Jan
        anniversaries keep the cycle at exactly 12 leave months."""
        emp = self._dubai('PC Annual MonthEnd', D(2039, 1, 31))
        self.run_months(D(2039, 1, 1), 14, user=emp.user_id)
        self.assertIsNone(self.bal(D(2039, 1, 1), emp.user_id))
        credits = self.credits(self.series(D(2039, 2, 1), 12, emp.user_id))
        self.assertEqual(credits, SCHEDULE)
        self.assertEqual(self.bal(D(2040, 1, 1), emp.user_id), 30)
        self.assertEqual(self.bal(D(2040, 2, 1), emp.user_id), 2)

    def test_04_doj_on_the_26th_belongs_to_next_leave_month(self):
        emp = self._dubai('PC Annual TwentySix', D(2039, 3, 26))
        self.run_months(D(2039, 3, 1), 13, user=emp.user_id)
        self.assertIsNone(self.bal(D(2039, 3, 1), emp.user_id))
        self.assertEqual(self.bal(D(2039, 4, 1), emp.user_id), 2)
        self.assertEqual(self.bal(D(2040, 3, 1), emp.user_id), 30)

    def test_05_leap_day_doj(self):
        """DOJ 29 Feb 2040 (leap year): anniversary falls back to 28 Feb 2041, which is the
        same leave month (March), so the cycle is still 12 months and 30 days."""
        emp = self._dubai('PC Annual Leap', D(2040, 2, 29))
        self.run_months(D(2040, 3, 1), 14, user=emp.user_id)
        credits = self.credits(self.series(D(2040, 3, 1), 12, emp.user_id))
        self.assertEqual(credits, SCHEDULE)
        self.assertEqual(self.bal(D(2041, 2, 1), emp.user_id), 30)
        self.assertEqual(self.bal(D(2041, 3, 1), emp.user_id), 2)
        self.assertEqual(self.bal(D(2041, 4, 1), emp.user_id), 5)

    # ------------------------------------------------------------ 6-7: no duplicates, cap
    def test_06_rerunning_the_cron_never_credits_twice(self):
        self.run_months(D(2039, 1, 1), 4)
        before = self.series(D(2039, 1, 1), 4)
        for _i in range(3):
            self.run_months(D(2039, 1, 1), 4)
            with on(D(2039, 3, 26)):
                self.Balance.update_monthly_leave_balances()   # Apr, already open
        self.assertEqual(self.series(D(2039, 1, 1), 4), before)
        self.assertEqual(before, [2, 5, 7, 10])
        self.assertEqual(self.Balance.search_count([
            ('user_id', '=', self.user.id), ('leave_type_id', '=', self.annual.id),
            ('date', '>=', D(2039, 1, 1))]), 4)

    def test_07_cycle_never_credits_more_than_30(self):
        """Even with a larger monthly figure the cycle stops crediting at 30."""
        self.annual.sudo().monthly_accrual_days = 3      # 36 a year uncapped, no extra day
        self.run_months(D(2039, 1, 1), 12)
        values = self.series(D(2039, 1, 1), 12)
        self.assertEqual(values[-1], 30)
        self.assertEqual(max(values), 30)
        self.assertEqual(self.credits(values)[-2:], [0, 0])
        self.assertEqual(sum(self.credits(values)), 30)

    # ------------------------------------------------------------ 8-9: requests
    def test_08_partial_and_multiple_requests_reach_projected_months(self):
        """A half day and a 2-day request approved in March (month 3, balance 7) are taken off
        March and every month already projected in the same cycle, never the next cycle."""
        self.run_months(D(2039, 1, 1), 13)                # Jan 2039 - Jan 2040 projected
        with on(D(2039, 3, 10)):
            self.approve(self.request(D(2039, 3, 14), 1, half=True))
            self.approve(self.request(D(2039, 4, 4), 2))
        self.assertEqual(self.bal(D(2039, 2, 1)), 5, "past month untouched")
        self.assertEqual(self.bal(D(2039, 3, 1)), 7 - 2.5)
        self.assertEqual(self.bal(D(2039, 4, 1)), 10 - 2.5)
        self.assertEqual(self.bal(D(2039, 12, 1)), 30 - 2.5)
        self.assertEqual(self.bal(D(2040, 1, 1)), 2, "next cycle starts from zero")
        # the next month opened by the cron after the approvals builds on the reduced figure
        self.Balance.search([('user_id', '=', self.user.id), ('leave_type_id', '=', self.annual.id),
                             ('date', '>', D(2039, 3, 1))]).unlink()
        self.run_months(D(2039, 4, 1), 2)
        self.assertEqual(self.series(D(2039, 4, 1), 2), [7.5, 9.5])

    def test_09_more_than_the_balance_is_refused(self):
        self.run_months(D(2039, 1, 1), 3)                 # March: 7
        with on(D(2039, 3, 10)):
            with self.assertRaises(UserError):
                self.approve(self.request(D(2039, 3, 14), 8))
            self.approve(self.request(D(2039, 3, 14), 7))
        self.assertEqual(self.bal(D(2039, 3, 1)), 0)

    def test_10_pending_rejected_cancelled_do_not_count(self):
        """Manual reset rebuilds the month from the cycle's credits less APPROVED days only."""
        self.run_months(D(2039, 1, 1), 3)
        self.request(D(2039, 1, 20), 2, state='approved')
        self.request(D(2039, 2, 3), 3, state='rejected')
        self.request(D(2039, 2, 10), 4, state='cancelled')
        self.request(D(2039, 3, 3), 1, state='draft')
        self.request(D(2039, 3, 5), 1, state='waiting_manager')
        with on(D(2039, 3, 10)):
            self.Balance.action_manual_reset_leaves()
        self.assertEqual(self.bal(D(2039, 3, 1)), 7 - 2)

    # ------------------------------------------------------------ 11-12: other entry points
    def test_11_request_projection_uses_the_same_schedule(self):
        """A request starting in a later leave month may use what will have accrued by then
        - same credits as the cron, and a fresh start after the anniversary."""
        with on(D(2039, 3, 10)):
            may = self.request(D(2039, 5, 4), 1, state='draft')
            self.assertEqual(may._projected_raw_balance(7.0), 7 + 3 + 2)
            feb_next = self.request(D(2040, 2, 3), 1, state='draft')
            self.assertEqual(feb_next._projected_raw_balance(7.0), 2 + 3)

    def test_12_balance_wizard_without_a_row_shows_the_cycle_figure(self):
        self.request(D(2039, 3, 3), 1, state='approved')
        with on(D(2039, 4, 10)):                          # month 4: 2+3+2+3 = 10
            wiz = self.env['hr.leave.balance.wizard'].new(
                {'user_id': self.user.id, 'balance_year': '2039'})
            wiz._onchange_user_id()
            line = wiz.line_ids.filtered(lambda l: l.leave_type_id == self.annual)
            self.assertEqual(line.balance, 10 - 1)

    # ------------------------------------------------------------ 13: payroll
    def test_13_approved_annual_leave_is_paid_in_payroll(self):
        self.run_months(D(2039, 1, 1), 5)                 # May: 12
        with on(D(2039, 5, 1)):
            req = self.request(D(2039, 5, 2), 3)          # Mon 2 - Wed 4 May 2039
            self.approve(req)
        self.assertEqual(self.bal(D(2039, 5, 1)), 12 - 3)
        batch = self.Batch.with_user(self.officer_ae).with_company(self.co_ae).with_context(
            payroll_no_autofetch=True).create({
                'payroll_country_id': self.cfg_ae.id, 'month': MAY[0], 'year': MAY[1],
                'company_ids': [(6, 0, self.co_ae.ids)]})
        batch.action_fetch_employees()
        self._keep_only(batch, self.emp)
        batch.action_calculate()
        line = self._line(batch, self.emp)
        slip = line.sudo().payslip_id
        worked = {w.code: w.number_of_days for w in slip.worked_days_line_ids}
        self.assertEqual(worked.get('LEAVE'), 3)
        self.assertEqual(line.lop_days, 0)
        self.assertAlmostEqual(sum(slip.line_ids.filtered(lambda l: l.code == 'LOP').mapped('total')), 0.0)
        self.assertAlmostEqual(line.net, 6000.0, places=2)

    # ------------------------------------------------------------ 14-15: nothing else moves
    def test_14_other_leave_types_unchanged(self):
        india = self._employee('PC Annual India', 'india', self.co_in, wage=30000, basic_salary=30000)
        no_doj = self._dubai('PC Annual NoDOJ', D(2039, 1, 15))
        no_doj.sudo().doj = False
        # rows the user's country change projected from the real today (before any DOJ)
        self.Balance.search([('user_id', '=', no_doj.user_id.id)]).unlink()
        self.run_months(D(2039, 1, 1), 4, user=india.user_id)
        self.run_months(D(2039, 1, 1), 4, user=no_doj.user_id)
        self.run_months(D(2039, 1, 1), 4)
        self.assertEqual(self.series(D(2039, 1, 1), 4, india.user_id, self.casual), [1, 2, 3, 4])
        self.assertEqual(self.series(D(2039, 1, 1), 4, no_doj.user_id), [2, 4, 6, 8],
                         "no DOJ: generic +2 engine as before")
        self.assertEqual(self.series(D(2039, 1, 1), 4, lt=self.sick_full), [15, 15, 15, 15])

    def test_15_migration_adds_extra_days_once_and_keeps_history(self):
        """18.0.1.20 post-migrate on rows built by the old 2-day rule: the leave month in
        progress and the projected ones get +1 per even month reached; deductions/edits
        kept; earlier months untouched."""
        B = self.Balance
        for anchor, value in ((D(2039, 2, 1), 4), (D(2039, 3, 1), 5), (D(2039, 4, 1), 7),
                              (D(2039, 5, 1), 9)):             # 1 day already deducted from March on
            B.create({'user_id': self.user.id, 'leave_type_id': self.annual.id,
                      'date': anchor, 'balance': value})
        path = os.path.join(get_module_path('leave_management_rk'),
                            'migrations', '18.0.1.20', 'post-migrate.py')
        spec = importlib.util.spec_from_file_location('lm_rk_post_migrate_1_20', path)
        mig = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mig)
        with on(D(2039, 3, 10)):
            mig.migrate(self.env.cr, '18.0.1.19')
        self.env.invalidate_all()
        self.assertEqual(self.series(D(2039, 2, 1), 4), [4, 6, 9, 11])

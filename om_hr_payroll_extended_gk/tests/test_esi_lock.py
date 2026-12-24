from datetime import date
from unittest.mock import patch

from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from .common import CountryPayrollCase


@tagged('post_install', '-at_install', 'country_payroll', 'esi_lock')
class TestEsiLock(CountryPayrollCase):
    """Contract ESI toggle: ON / OFF by the ESI eligibility (Monthly CTC within 21,000), decided once per
    contribution period (April - September / October - March) and locked until the period ends."""

    def setUp(self):
        super().setUp()
        self.Period = self.env['hr.employee.esi.period']
        self.lo = self.emp_in_low.contract_ids[:1]      # Wage 20,000 -> Monthly CTC within the limit
        self.hi = self.emp_in.contract_ids[:1]          # Wage 40,000 -> above it

    def _on(self, day):
        Contract = type(self.env['hr.contract'])
        return patch.object(Contract, '_esi_today', lambda self_: day)

    def _sync(self):
        return self.env['hr.contract'].with_context(payroll_no_line_sync=True)

    def _period(self, employee, day):
        return self.Period._find(employee, self.Period._bounds(day.year, day.month)[0])

    def test_01_periods(self):
        self.assertEqual(self.Period._bounds(2026, 4)[:3], (date(2026, 4, 1), date(2026, 9, 30), 'Apr - Sep 2026'))
        self.assertEqual(self.Period._bounds(2026, 12)[:3],
                         (date(2026, 10, 1), date(2027, 3, 31), 'Oct 2026 - Mar 2027'))
        self.assertEqual(self.Period._bounds(2027, 3)[0], date(2026, 10, 1))

    def test_02_toggle_follows_eligibility_and_is_recorded(self):
        self.assertTrue(self.lo.esi_enabled)
        self.assertTrue(self.lo.esi_amount)
        self.assertFalse(self.hi.esi_enabled)
        self.assertEqual(self.hi.esi_amount, 0.0)
        today = self.lo._esi_today()
        self.assertTrue(self._period(self.emp_in_low, today).applicable)
        self.assertFalse(self._period(self.emp_in, today).applicable)
        self.assertIn('locked', self.lo.esi_period_note)

    def test_03_raise_above_limit_keeps_esi_until_period_end(self):
        day = date(2027, 1, 10)                                  # Oct 2026 - Mar 2027
        with self._on(day):
            self.lo.with_context(payroll_no_line_sync=True)._esi_lock()
            self.lo.with_context(payroll_no_line_sync=True).write({'wage': 30000.0, 'basic_salary': 21000.0})
            self.assertTrue(self.lo.esi_enabled, "salary increase mid-period: ESI stays")
            self.assertTrue(self.lo.esi_amount, "0.75% of the CTC even above the limit")
            with self.assertRaises(ValidationError):
                with self.env.cr.savepoint():
                    self.lo.write({'esi_amount': 0.0})
        with self._on(date(2027, 3, 31)):
            self._sync().browse(self.lo.id)._esi_lock()
            self.assertTrue(self.lo.esi_enabled, "still the same period on 31 March")
        with self._on(date(2027, 4, 1)):                         # next period: decided afresh
            self.env['hr.contract']._cron_esi_period()
            self.assertFalse(self.lo.esi_enabled)
            self.assertEqual(self.lo.esi_amount, 0.0)
            self.assertFalse(self._period(self.emp_in_low, date(2027, 4, 1)).applicable)

    def test_04_not_applicable_stays_off_cannot_be_added(self):
        with self._on(date(2027, 1, 10)):
            self.hi._esi_lock()
            self.assertFalse(self.hi.esi_enabled)
            with self.assertRaises(ValidationError):
                with self.env.cr.savepoint():
                    self.hi.write({'esi_amount': 300.0})
            # a small change that stays above the limit: still OFF
            self.hi.with_context(payroll_no_line_sync=True).write({'wage': 39000.0})
            self.assertFalse(self.hi.esi_enabled)

    def test_05_salary_cut_within_limit_turns_on_and_locks(self):
        day = date(2027, 1, 10)
        with self._on(day):
            self.hi._esi_lock()
            self.assertFalse(self.hi.esi_enabled)
            self.hi.with_context(payroll_no_line_sync=True).write({'wage': 18000.0, 'basic_salary': 12600.0})
            self.assertTrue(self.hi.esi_enabled, "within the limit: statutory coverage from now on")
            rec = self._period(self.emp_in, day)
            self.assertTrue(rec.applicable)
            self.assertIn('came within', rec.reason)
            self.hi.with_context(payroll_no_line_sync=True).write({'wage': 40000.0, 'basic_salary': 20000.0})
            self.assertTrue(self.hi.esi_enabled, "locked ON for the rest of the period")

    def test_06_payroll_follows_the_period_decision(self):
        # payroll month March 2039 -> period Oct 2038 - Mar 2039, decided at the first payroll
        batch = self._calculated(self.cfg_in)
        lo, hi = self._line(batch, self.emp_in_low), self._line(batch, self.emp_in)
        self.assertTrue(lo.esi_covered)
        self.assertTrue(lo.esi > 0)
        self.assertIn('Oct 2038 - Mar 2039', lo.esi_status)
        self.assertFalse(hi.esi_covered)
        rec = self._period(self.emp_in, date(2039, 3, 1))
        self.assertFalse(rec.applicable)
        # a month whose pay drops under the limit through Loss of Pay does not bring ESI for a locked-out employee
        with self.fake_attendance():
            hi.with_user(self.officer_in).write({'lop_days': 20.0})
        hi.invalidate_recordset()
        self.assertFalse(hi.esi_covered)
        self.assertEqual(hi.esi, 0.0)
        # a locked-in employee keeps ESI whatever the month's pay
        self.Period.sudo()._find(self.emp_in, date(2038, 10, 1)).applicable = True
        with self.fake_attendance():
            hi.with_user(self.officer_in).write({'lop_days': 0.0})
        hi.invalidate_recordset()
        self.assertTrue(hi.esi_covered)
        self.assertTrue(hi.esi > 0)

    def test_06b_payroll_esi_cannot_be_removed_or_added(self):
        batch = self._calculated(self.cfg_in)
        lo, hi = self._line(batch, self.emp_in_low), self._line(batch, self.emp_in)
        with self.fake_attendance():
            with self.assertRaises(UserError):
                with self.env.cr.savepoint():
                    lo.with_user(self.officer_in).write({'esi': 0.0})
            with self.assertRaises(UserError):
                with self.env.cr.savepoint():
                    hi.with_user(self.officer_in).write({'esi': 100.0})
            lo.with_user(self.officer_in).write({'esi': lo.esi + 10.0})      # an adjustment is allowed
        self.assertTrue(lo.esi > 0)

    def test_07_stipend_has_no_esi(self):
        self.lo.write({'structure_type_id': self.env.ref('om_hr_payroll_extended_gk.structure_type_stipend').id})
        self.assertFalse(self.lo.esi_enabled)
        self.assertEqual(self.lo.esi_amount, 0.0)

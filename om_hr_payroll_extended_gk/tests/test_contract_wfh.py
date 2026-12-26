from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form, tagged

from .common import CountryPayrollCase


@tagged('post_install', '-at_install', 'country_payroll', 'contract_wfh')
class TestContractWfh(CountryPayrollCase):
    """Contract > Monthly Deductions > Work From Home + No. of Work From Home Days (India)."""

    def setUp(self):
        super().setUp()
        self.contract = self.emp_in.contract_ids[:1]
        self.batch = self._calculated(self.cfg_in)
        self.line = self._line(self.batch, self.emp_in)

    def _set(self, **vals):
        with self.fake_attendance():
            self.contract.write(vals)
        self.line.invalidate_recordset()

    def _wfh_slip(self):
        return self.line.payslip_id.line_ids.filtered(lambda l: l.code == 'PAYROLL_WFH')

    def test_01_toggle_and_days_reach_payroll_and_payslip(self):
        line, net, gross = self.line, self.line.net, self.line.gross
        self.assertEqual((self.contract.work_from_home, self.contract.wfh_days), (False, 30.0))
        self.assertFalse(line.wfh_deduction)
        self._set(work_from_home=True)
        self.assertEqual(line.wfh_deduction, round(gross * 0.04, 2), "30 days = 4% of the Gross")
        self._set(wfh_days=12)
        expected = round(gross / 30 * 0.04 * 12, 2)
        self.assertEqual((line.wfh_days, line.wfh_deduction), (12.0, expected))
        self.assertAlmostEqual(line.net, net - expected, places=2)
        self.assertEqual(self._wfh_slip().total, -expected)
        html = self.env['ir.actions.report']._render_qweb_html('om_hr_payroll.report_payslip', line.payslip_id.ids)[0]
        html = html.decode() if isinstance(html, bytes) else html
        self.assertIn('Work From Home Deduction', html)
        self.assertIn('{:,.2f}'.format(expected), html)
        self._set(wfh_days=0)
        self.assertEqual(line.wfh_deduction, 0.0)
        self._set(work_from_home=False, wfh_days=30)
        self.assertEqual((line.wfh_deduction, line.net), (0.0, net))

    def test_02_changes_are_in_the_contract_chatter(self):
        self.env.flush_all()
        self.cr.precommit.run()
        contract = self.contract.with_context(tracking_disable=False, mail_notrack=False)
        before = contract.message_ids
        with self.fake_attendance():
            contract.write({'work_from_home': True, 'wfh_days': 18})
        self.env.flush_all()
        self.cr.precommit.run()
        contract.invalidate_recordset()
        values = (contract.message_ids - before).sudo().tracking_value_ids
        days = values.filtered(lambda v: v.field_id.name == 'wfh_days')
        self.assertEqual((days.old_value_float, days.new_value_float), (30.0, 18.0))
        self.assertTrue(values.filtered(lambda v: v.field_id.name == 'work_from_home'))

    def test_03_days_limits(self):
        for days in (31, -1):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                self.contract.write({'wfh_days': days})
            with self.assertRaises(UserError):
                self.line.with_user(self.officer_in).write({'wfh_days': days})

    def test_04_typed_on_the_payroll_is_for_that_month_only(self):
        line, officer = self.line, self.line.with_user(self.officer_in)
        self._set(work_from_home=True, wfh_days=20)
        with self.fake_attendance():
            officer.write({'wfh_days': 5})
        self.assertEqual(line.wfh_deduction, round(line.gross / 30 * 0.04 * 5, 2))
        self.assertEqual(self.contract.wfh_days, 20.0)
        self._set(wfh_days=22)
        self.assertEqual(line.wfh_days, 5.0, "typed value kept")
        with self.fake_attendance():
            officer.action_reset_manual()
        self.assertEqual((line.work_from_home, line.wfh_days), (True, 22.0))
        # typed back to the contract's value: follows the contract again
        with self.fake_attendance():
            officer.write({'work_from_home': False})
            officer.write({'work_from_home': True})
        self.assertNotIn('work_from_home', line._manual())

    def test_05_dubai_and_stipend_never(self):
        dubai = self.emp_ae.contract_ids[:1]
        dubai.write({'work_from_home': True})
        line = self._line(self._calculated(self.cfg_ae), self.emp_ae)
        self.assertEqual((line.work_from_home, line.wfh_deduction), (False, 0.0))
        stipend = self.env.ref('om_hr_payroll_extended_gk.structure_type_stipend')
        self._set(work_from_home=True)
        self.assertTrue(self.line.wfh_deduction)
        self._set(structure_type_id=stipend.id)
        self.assertFalse(self.contract.work_from_home)
        self.assertEqual((self.line.work_from_home, self.line.wfh_deduction), (False, 0.0))
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.contract.write({'work_from_home': True})

    def test_06_contract_form(self):
        with Form(self.contract) as form:
            form.work_from_home = True
            self.assertEqual(form.wfh_days, 30.0)
            form.wfh_days = 15
        self.assertEqual((self.contract.work_from_home, self.contract.wfh_days), (True, 15.0))

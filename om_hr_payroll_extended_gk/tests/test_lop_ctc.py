from odoo.tests import Form, tagged

from .common import CountryPayrollCase


@tagged('post_install', '-at_install', 'country_payroll', 'lop_ctc')
class TestLopReducesCtc(CountryPayrollCase):
    """India, Loss of Pay Reduces the Monthly CTC: in a month with LOP days the salary is split from
    Monthly CTC - Monthly CTC / days x LOP days with the contract's calculation (Basic 60% / 70%, PF, ESI),
    no Loss of Pay deduction on top; the contract's Monthly CTC never changes; no LOP = as before."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cfg_in.lop_reduces_ctc = True

    def _ctc(self, employee, ctc):
        contract = employee.contract_ids[:1].with_context(payroll_no_line_sync=True)
        with Form(contract) as f:
            f.monthly_ctc = ctc + 1          # a different CTC first: typing the same value changes nothing
            f.monthly_ctc = ctc
        return contract

    def _run(self, late=None):
        self.worked_overrides = {e.id: {'late': late} for e in (self.emp_in, self.emp_in_low) if late}
        batch = self._calculated(self.cfg_in)
        return self._line(batch, self.emp_in), self._line(batch, self.emp_in_low)

    def test_01_no_lop_unchanged(self):
        contract = self._ctc(self.emp_in, 40000.0)
        hi, _lo = self._run()
        self.assertFalse(hi.lop_days)
        self.assertEqual((hi.basic, hi.gross, hi.epf, hi.lop_amount), (24000.0, 37120.0, 2880.0, 0.0))
        self.assertFalse(hi.payslip_id.lop_in_ctc)
        self.assertEqual((hi.lop_ctc_amount, hi.lop_adjusted_ctc), (0.0, 0.0))
        self.assertEqual(contract.monthly_ctc, 40000.0)

    def test_02_lop_month_above_25000(self):
        contract = self._ctc(self.emp_in, 40000.0)
        hi, _lo = self._run(late=2.0)
        slip = hi.payslip_id
        days, total = hi.lop_days, hi.total_days
        self.assertTrue(days)
        lop = round(40000.0 / total * days, 2)
        adjusted = round(40000.0 - lop, 2)
        self.assertTrue(slip.lop_in_ctc)
        self.assertEqual((slip.lop_ctc_days, slip.lop_ctc_amount, slip.lop_adjusted_ctc), (days, lop, adjusted))
        self.assertEqual((hi.lop_ctc_amount, hi.lop_adjusted_ctc), (lop, adjusted))
        # the month's split of the Revised Monthly CTC: Basic 60% of it, Wage = it - Employer EPS / EPF
        basic = round(adjusted * 0.6, 2)
        self.assertEqual(hi.basic, basic)
        self.assertEqual(slip.pf_basic_source, 'ctc_after_lop')
        wage = contract._wage_from_ctc(adjusted, esi_covered=False)
        self.assertEqual(slip.lop_adjusted_wage, wage)
        self.assertAlmostEqual(hi.gross, wage, places=2)
        self.assertEqual(hi.lop_amount, 0.0, "LOP is already out of the earnings: not deducted again")
        pf_wage = min(hi.sudo()._round_rupee(basic), 25000.0)
        self.assertEqual(hi.epf, hi.sudo()._round_rupee(pf_wage * 0.12))
        self.assertEqual(hi.pf_employer_eps + hi.pf_employer_epf, hi.sudo()._round_rupee(pf_wage * 0.12, 'up'))
        self.assertAlmostEqual(wage + hi.pf_employer_eps + hi.pf_employer_epf, adjusted, delta=1.0)
        self.assertAlmostEqual(hi.net, hi.gross - hi.total_deductions, places=2)
        self.assertAlmostEqual(hi.total_deductions, hi.epf + hi.esi + hi.total_other_deductions, places=2)
        self.assertFalse(slip.line_ids.filtered(lambda l: l.code == 'LOP' and l.total))
        # the contract keeps its Monthly CTC and split
        self.assertEqual((contract.monthly_ctc, contract.wage, contract.basic_salary), (40000.0, 37120.0, 24000.0))
        # payslip PDF
        html = self.env['ir.actions.report']._render_qweb_html('om_hr_payroll.report_payslip', slip.ids)[0]
        html = html.decode() if isinstance(html, bytes) else html
        # payslip PDF: LOP Deduction (on the Monthly CTC) under Monthly CTC; no Revised Monthly CTC row
        self.assertIn('LOP Deduction', html)
        self.assertIn('{:,.2f}'.format(lop), html)
        self.assertNotIn('Revised Monthly CTC', html)
        self.assertIn('40,000.00', html)

    def test_03_lop_month_up_to_25000_with_esi(self):
        contract = self._ctc(self.emp_in_low, 21000.0)
        self.assertTrue(contract.esi_enabled)
        _hi, lo = self._run(late=2.0)
        slip = lo.payslip_id
        adjusted = round(21000.0 - round(21000.0 / lo.total_days * lo.lop_days, 2), 2)
        self.assertEqual(slip.lop_adjusted_ctc, adjusted)
        wage = contract._wage_from_ctc(adjusted, esi_covered=True)
        self.assertAlmostEqual(lo.gross, wage, places=2)
        self.assertEqual(lo.basic, round(wage * 0.7, 2), "Revised Monthly CTC within 25,000: 70% of the Wage")
        self.assertTrue(lo.esi_covered)
        # deductions from the Revised Monthly CTC, as the contract splits a CTC: ESI 0.75% / 3.25% of it
        self.assertEqual(lo.esi, lo.sudo()._round_rupee(adjusted * 0.0075, 'up'))
        self.assertEqual(lo.esi_employer, lo.sudo()._round_rupee(adjusted * 0.0325, 'up'))
        self.assertEqual(lo.lop_amount, 0.0)
        # Wage + Employer EPS / EPF / ESI = the Revised Monthly CTC
        self.assertAlmostEqual(lo.gross + lo.pf_employer_eps + lo.pf_employer_epf + lo.esi_employer, adjusted,
                               delta=1.0)

    def test_03b_no_lop_esi_as_on_the_contract(self):
        contract = self._ctc(self.emp_in_low, 21000.0)
        _hi, lo = self._run()
        self.assertFalse(lo.lop_days)
        self.assertEqual((lo.esi, lo.esi_employer), (contract.esi_amount, contract.employer_esi_amount))
        self.assertEqual((lo.epf, lo.pf_employer_eps, lo.pf_employer_epf),
                         (contract.epf_amount, contract.employer_eps_amount, contract.employer_epf_amount))
        self.assertAlmostEqual(lo.gross + lo.pf_employer_eps + lo.pf_employer_epf + lo.esi_employer, 21000.0,
                               places=2)

    def test_04_typed_basic_is_scaled(self):
        contract = self.emp_in.contract_ids[:1]           # Wage 40,000, Basic 20,000 typed, no PF: CTC 40,000
        self.assertEqual((contract.monthly_ctc, contract.basic_salary), (40000.0, 20000.0))
        hi, _lo = self._run(late=2.0)
        adjusted = hi.payslip_id.lop_adjusted_ctc
        self.assertEqual(hi.basic, round(20000.0 * adjusted / 40000.0, 2))
        self.assertAlmostEqual(hi.gross, adjusted, places=2, msg="no PF on the contract: Wage = Monthly CTC")
        self.assertEqual(hi.epf, 0.0)

    def test_05_switch_off_keeps_the_lop_deduction(self):
        self.cfg_in.lop_reduces_ctc = False
        self._ctc(self.emp_in, 40000.0)
        hi, _lo = self._run(late=2.0)
        self.assertFalse(hi.payslip_id.lop_in_ctc)
        self.assertTrue(hi.lop_amount)
        self.assertAlmostEqual(hi.gross, 37120.0, places=2)

    def test_06_dubai_unchanged(self):
        self.worked_overrides = {self.emp_ae.id: {'late': 2.0}}
        batch = self._calculated(self.cfg_ae)
        ae = self._line(batch, self.emp_ae)
        self.assertTrue(ae.lop_amount)
        self.assertFalse(ae.payslip_id.lop_in_ctc)
        self.assertAlmostEqual(ae.gross, 10000.0, places=2)

    def test_07_consolidated_sheet(self):
        self._ctc(self.emp_in, 40000.0)
        self.worked_overrides = {self.emp_in.id: {'late': 2.0}}
        batch = self._calculated(self.cfg_in)
        hi = self._line(batch, self.emp_in)
        data = batch.with_user(self.officer_in).sheet_data()
        keys = [c['key'] for c in data['columns']]
        for key in ('contract_ctc', 'lop_ctc_amount', 'lop_adjusted_ctc'):
            self.assertIn(key, keys)
        row = next(r for r in data['rows'] if r['id'] == hi.id)
        self.assertTrue(row['lop_in_ctc'])
        self.assertEqual(row['values']['contract_ctc'], 40000.0)
        self.assertEqual(row['values']['lop_adjusted_ctc'], hi.payslip_id.lop_adjusted_ctc)
        self.assertEqual(hi.sudo()._lop_amount_preview(3.0), 0.0)
        ae_keys = [c['key'] for c in self._calculated(self.cfg_ae).with_user(self.officer_ae).sheet_data()['columns']]
        self.assertNotIn('lop_adjusted_ctc', ae_keys)

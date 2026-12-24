from odoo.exceptions import UserError
from odoo.tests import Form, tagged

from .common import CountryPayrollCase


@tagged('post_install', '-at_install', 'country_payroll', 'employer_pf')
class TestEmployerPf(CountryPayrollCase):
    """India PF from the Basic Salary field: Employee PF 12%, Employer EPS 8.33% (up), Employer EPF
    = 12% (up) - EPS (3.67%), Basic counted up to 25,000; on the contract, the payroll line, the
    payslip (Company Contribution, deducted from Net with the deductions) and the reports; all editable."""

    def _contract(self, employee):
        return employee.contract_ids[:1]

    def _figures(self, contract):
        return (contract.epf_amount, contract.employer_eps_amount, contract.employer_epf_amount)

    # ------------------------------------------------------------ contract
    def test_01_contract_wage_split_india(self):
        contract = self._contract(self.emp_in)
        with Form(contract) as f:
            f.wage = 40000.0                         # Monthly CTC 43,000 (above 25,000): Basic 60% of it
            self.assertEqual((f.basic_salary, f.other_allowance, f.monthly_ctc), (25800.0, 14200.0, 43000.0),
                             "60% of the Monthly CTC, rest Other Allowance")
            self.assertEqual((f.hra, f.da, f.travel_allowance, f.medical_allowance), (0, 0, 0, 0))
            # Basic above 25,000: PF on the 25,000 cap
            self.assertEqual((f.epf_amount, f.employer_eps_amount, f.employer_epf_amount), (3000.0, 2083.0, 917.0))
            f.wage = 54000.0
            self.assertEqual((f.basic_salary, f.other_allowance), (34200.0, 19800.0))
            f.wage = 25000.0                         # Monthly CTC 26,940
            self.assertEqual((f.basic_salary, f.other_allowance), (16164.0, 8836.0))
            # Basic below 25,000: 12% / 8.33% / 3.67% of the Basic Salary
            self.assertEqual((f.epf_amount, f.employer_eps_amount, f.employer_epf_amount), (1940.0, 1347.0, 593.0))
            f.wage = 20000.0
            self.assertEqual((f.basic_salary, f.other_allowance), (14000.0, 6000.0))
            # a typed component: Other Allowance balances to the Wage again
            f.hra = 2000.0
            self.assertEqual(f.other_allowance, 4000.0)
            f.basic_salary = 15000.0
            self.assertEqual(f.other_allowance, 3000.0)
            f.basic_salary = 19000.0
            self.assertEqual(f.other_allowance, 0.0, "never below 0")
            f.basic_salary = 14000.0
            f.hra = 0.0
            self.assertEqual(f.other_allowance, 6000.0)
            self.assertEqual((f.hra, f.da, f.travel_allowance, f.medical_allowance), (0, 0, 0, 0))
        self.assertEqual((contract.wage, contract.basic_salary, contract.hra, contract.other_allowance),
                         (20000.0, 14000.0, 0.0, 6000.0))
        self.assertEqual(self._figures(contract), (1680.0, 1167.0, 513.0))
        self.assertFalse(contract.epf_manual or contract.employer_pf_manual)

    def test_01b_contract_monthly_ctc(self):
        """Monthly CTC typed: Wage = CTC - Employer Contributions (Employer EPS + EPF, 12% of the Basic),
        then the usual split; typed Wage: Monthly CTC = Wage + Employer Contributions."""
        contract = self._contract(self.emp_in)
        with Form(contract) as f:
            f.monthly_ctc = 27100.0                  # above 25,000: Basic = 60% of the Monthly CTC
            self.assertEqual((f.wage, f.basic_salary, f.other_allowance), (25148.0, 16260.0, 8888.0))
            self.assertEqual((f.epf_amount, f.employer_eps_amount, f.employer_epf_amount), (1951.0, 1355.0, 597.0))
            self.assertEqual(f.monthly_ctc, 27100.0)
            f.monthly_ctc = 43000.0                  # Basic 25,800, PF wage capped at 25,000: employer 3,000
            self.assertEqual((f.wage, f.basic_salary, f.employer_eps_amount, f.employer_epf_amount),
                             (40000.0, 25800.0, 2083.0, 917.0))
            f.monthly_ctc = 30000.0
            self.assertEqual(f.wage + f.employer_eps_amount + f.employer_epf_amount, 30000.0)
            self.assertEqual(f.employer_esi_amount, 0.0, "Monthly CTC above the ESI limit: no ESI")
            f.wage = 20000.0                         # typed Wage: the CTC follows
            self.assertEqual((f.basic_salary, f.employer_eps_amount, f.employer_epf_amount), (14000.0, 1167.0, 513.0))
            # ESI goes by the Monthly CTC: 20,000 + 1,680 = 21,680 is above 21,000 -> no ESI
            self.assertEqual((f.esi_amount, f.employer_esi_amount, f.monthly_ctc), (0.0, 0.0, 21680.0))
            # typed CTC within the limit: Employee ESI 0.75% / Employer ESI 3.25% of the CTC (rounded up);
            # Wage = CTC - EPS - EPF - Employer ESI
            f.monthly_ctc = 20900.0
            self.assertEqual((f.esi_amount, f.employer_esi_amount), (157.0, 680.0))
            self.assertEqual((f.wage, f.employer_eps_amount, f.employer_epf_amount), (18653.0, 1088.0, 479.0))
            self.assertEqual(f.monthly_ctc, 20900.0)
        self.assertEqual((contract.wage, contract.monthly_ctc, contract.esi_amount, contract.employer_esi_amount),
                         (18653.0, 20900.0, 157.0, 680.0))
        self.assertTrue(contract.esi_enabled)
        no_sync = contract.with_context(payroll_no_line_sync=True)
        no_sync.esi_applicable = 'no'               # not eligible: no ESI, the CTC drops by the Employer ESI
        self.assertEqual((contract.esi_enabled, contract.esi_amount, contract.employer_esi_amount,
                          contract.monthly_ctc), (False, 0.0, 0.0, 20220.0))
        no_sync.esi_applicable = 'auto'
        self.assertEqual((contract.esi_amount, contract.employer_esi_amount, contract.monthly_ctc),
                         (157.0, 680.0, 20900.0))
        cfg = self.env['payroll.country']._india_config()
        settings = self.env['hr.payslip']._india_pf_settings()
        for ctc in (1000.0, 15000.0, 20900.0, 21000.0, 21001.0, 21679.0, 22330.0, 37857.0, 38000.0, 100000.0):
            wage = contract._wage_from_ctc(ctc)
            # ESI is locked ON for the period here: the Employer ESI applies whatever the CTC
            pf = contract._employer_pf_of_basic(contract._india_basic_of_ctc(ctc, settings), cfg) \
                if contract._india_ctc_above_threshold(ctc, settings) \
                else contract._employer_pf_of_wage(wage, cfg, settings)
            employer = pf \
                + contract._esi_of_ctc(ctc, cfg, any_ctc=contract.esi_enabled)[1]
            self.assertLessEqual(wage + employer, ctc)
            self.assertGreaterEqual(wage + employer, ctc - 1, ctc)
        # Dubai: no employer PF, Monthly CTC = Wage
        dubai = self._contract(self.emp_ae)
        self.assertEqual(dubai.monthly_ctc, dubai.wage)

    def test_02_contract_wage_split_not_for_dubai(self):
        contract = self._contract(self.emp_ae)
        with Form(contract) as f:
            f.wage = 12000.0
            f.basic_salary = 7000.0
            self.assertEqual((f.hra, f.other_allowance), (3000.0, 1000.0))
        self.assertEqual(self._figures(contract), (0.0, 0.0, 0.0), "India only")

    def test_03_contract_figures_from_basic(self):
        contract = self._contract(self.emp_in)          # Basic 20,000, fixture Employee PF 0
        self.assertEqual(self._figures(contract), (0.0, 0.0, 0.0), "Employee PF 0 = no PF, no employer share")
        contract.basic_salary = 18000.0                 # a new Basic recalculates all three
        self.assertEqual(self._figures(contract), (2160.0, 1500.0, 660.0))
        contract.basic_salary = 30000.0                 # Basic counted up to 25,000
        self.assertEqual(self._figures(contract), (3000.0, 2083.0, 917.0))
        self.assertFalse(self._contract(self.emp_in_low).epf_amount)

    def test_04_contract_amounts_editable(self):
        contract = self._contract(self.emp_in)
        contract.basic_salary = 20000.0
        self.assertEqual(self._figures(contract), (2400.0, 1666.0, 734.0))
        with Form(contract) as f:
            f.epf_amount = 1800.0
            f.employer_eps_amount = 1200.0
            f.employer_epf_amount = 500.0
        self.assertEqual(self._figures(contract), (1800.0, 1200.0, 500.0), "typed amounts are kept")
        self.assertTrue(contract.epf_manual and contract.employer_pf_manual)
        # typing the calculated amounts back = not typed
        contract.write({'epf_amount': 2400.0})
        contract.write({'employer_eps_amount': 1666.0, 'employer_epf_amount': 734.0})
        self.assertFalse(contract.epf_manual or contract.employer_pf_manual)
        # typed, then a new Basic: everything follows the Basic again
        contract.write({'epf_amount': 100.0})
        self.assertTrue(contract.epf_manual)
        with Form(contract) as f:
            f.basic_salary = 15000.0
            self.assertEqual((f.epf_amount, f.employer_eps_amount, f.employer_epf_amount), (1800.0, 1250.0, 550.0))
        self.assertEqual(self._figures(contract), (1800.0, 1250.0, 550.0))
        self.assertFalse(contract.epf_manual or contract.employer_pf_manual)
        # new Basic and a typed amount in the same edit: the typed amount wins
        with Form(contract) as f:
            f.basic_salary = 25000.0
            f.employer_eps_amount = 2000.0
        self.assertEqual(self._figures(contract), (3000.0, 2000.0, 917.0))
        self.assertTrue(contract.employer_pf_manual)

    # ------------------------------------------------------------ payroll line + payslip
    def test_05_line_and_payslip(self):
        self._contract(self.emp_in).write({'epf_amount': 2400.0})      # = 12% of Basic 20,000
        batch = self._calculated(self.cfg_in)
        hi = self._line(batch, self.emp_in)
        lo = self._line(batch, self.emp_in_low)
        # wage 40,000: payslip Basic = contract Basic 20,000 = PF wage
        self.assertEqual((hi.basic, hi.pf_wage, hi.epf, hi.pf_employer_eps, hi.pf_employer_epf),
                         (20000.0, 20000.0, 2400.0, 1666.0, 734.0))
        self.assertEqual(hi.pf_employer_eps + hi.pf_employer_epf, hi.epf, "employer 12% = employee 12%")
        self.assertEqual((lo.epf, lo.pf_employer_eps, lo.pf_employer_epf), (0.0, 0.0, 0.0), "no PF, no employer share")
        slip = hi.payslip_id
        by_code = {l.code: l for l in slip.line_ids}
        self.assertEqual((by_code['PAYROLL_ER_EPS'].total, by_code['PAYROLL_ER_EPF'].total), (1666.0, 734.0))
        self.assertEqual(by_code['EPF'].total, -2400.0)
        self.assertEqual(by_code['PAYROLL_ER_EPS'].category_id.code, 'COMP')
        ded = abs(sum(l.total for l in slip.line_ids if l.category_id.code == 'DED'))
        self.assertAlmostEqual(by_code['NET'].total, by_code['GROSS'].total - ded, places=2,
                               msg="employer EPS / EPF are Employer Contributions, not taken off Net")
        self.assertAlmostEqual(hi.total_deductions, hi.epf + hi.esi + hi.lop_amount + hi.total_other_deductions,
                               places=2)
        self.assertAlmostEqual(hi.net, hi.gross - hi.total_deductions, places=2)
        self.assertAlmostEqual(hi.net, by_code['NET'].total, places=2)
        self.assertFalse(lo.payslip_id.line_ids.filtered(lambda l: l.code in ('PAYROLL_ER_EPS', 'PAYROLL_ER_EPF')))
        ae_batch = self._calculated(self.cfg_ae)
        ae = self._line(ae_batch, self.emp_ae)
        self.assertEqual((ae.pf_employer_eps, ae.pf_employer_epf), (0.0, 0.0))

        # payslip PDF: not in the Deductions column; Employer PF (EPS + EPF) in the Employer Contributions box
        html = self.env['ir.actions.report']._render_qweb_html('om_hr_payroll.report_payslip', slip.ids)[0]
        html = html.decode() if isinstance(html, bytes) else html
        self.assertNotIn('Employer EPS (Employer Contribution)', html)
        self.assertNotIn('Employer EPF (Employer Contribution)', html)
        # the contract's Employer Contributions; no Employee ESI deducted: no Employer ESI row
        self.assertEqual(slip._payslip_employer_contributions(), [('Employer EPS', 1666.0), ('Employer EPF', 734.0)])
        self.assertIn('Employer Contributions', html)
        self.assertRegex(html, r'Employer EPS</span></div>\s*<div class="rkps_icell rkps_r">\s*<span[^>]*>[^<]*'
                               r'<span class="oe_currency_value">1,666\.00')
        self.assertNotIn('Employer ESI', html)
        self.assertIn('{:,.2f}'.format(ded), html, "Total Deductions = the employee's deductions")
        self.assertIn('{:,.2f}'.format(by_code['NET'].total), html, "Net Pay = the NET line")
        # typed on the contract: the payslip prints the contract's figure
        with self.fake_attendance():
            self._contract(self.emp_in).write({'employer_epf_amount': 800.0})
        self.assertEqual(hi.payslip_id._payslip_employer_contributions(),
                         [('Employer EPS', 1666.0), ('Employer EPF', 800.0)])

        # registers: PDF group 'emp' and the Excel columns
        wizard = self.env['payroll.country.report.wizard']
        cols = wizard._register_columns(True)
        ded_keys = [c[1] for c in cols if c[0] == 'ded']
        self.assertEqual(ded_keys[-1], 'total_deductions')
        self.assertFalse({'pf_employer_eps', 'pf_employer_epf', 'esi_employer'} & set(ded_keys))
        self.assertEqual([c[1] for c in cols if c[0] == 'emp'], ['pf_employer_eps', 'pf_employer_epf', 'esi_employer'])
        self.assertFalse({'pf_employer_eps', 'pf_employer_epf', 'esi_employer'}
                         & {c[1] for c in wizard._register_columns(False)},
                         "India only")
        keys = [c[0] for c in wizard.COLUMNS]
        self.assertIn('pf_employer_eps', keys)
        self.assertIn('pf_employer_epf', keys)

    def test_06_lop_month_follows_the_month_basic(self):
        """Basic below 25,000 after Loss of Pay: PF on that month's Basic (70% of salary after LOP)."""
        contract = self._contract(self.emp_in_low)          # wage 20,000
        contract.basic_salary = 14000.0                     # a new Basic calculates the Employee PF
        self.assertEqual(self._figures(contract), (1680.0, 1167.0, 513.0))
        self.assertFalse(contract.epf_manual)
        self.worked_overrides = {self.emp_in_low.id: {'late': 2.0}}
        batch = self._calculated(self.cfg_in)
        line = self._line(batch, self.emp_in_low)
        self.assertTrue(line.lop_amount)
        self.assertEqual(line.pf_wage, round(line.basic))
        self.assertLess(line.pf_wage, 14000.0)
        self.assertEqual(line.epf, line.sudo()._round_rupee(line.pf_wage * 0.12))
        self.assertEqual(line.pf_employer_eps + line.pf_employer_epf, line.sudo()._round_rupee(line.pf_wage * 0.12, 'up'))

    def test_07_contract_typed_amounts_flow_to_payroll(self):
        contract = self._contract(self.emp_in)
        contract.write({'epf_amount': 1800.0})
        contract.write({'employer_eps_amount': 1500.0, 'employer_epf_amount': 600.0})
        self.assertTrue(contract.epf_manual and contract.employer_pf_manual)
        batch = self._calculated(self.cfg_in)
        line = self._line(batch, self.emp_in)
        self.assertEqual((line.epf, line.calc_epf), (1800.0, 1800.0))
        self.assertEqual((line.pf_employer_eps, line.pf_employer_epf), (1500.0, 600.0))
        self.assertEqual((line.calc_pf_employer_eps, line.calc_pf_employer_epf), (1500.0, 600.0))
        codes = {l.code: l.total for l in line.payslip_id.line_ids}
        self.assertEqual((codes['EPF'], codes['PAYROLL_ER_EPS'], codes['PAYROLL_ER_EPF']), (-1800.0, 1500.0, 600.0))
        # a contract change while the batch is open refreshes the line
        contract.write({'employer_eps_amount': 1400.0})
        self.assertEqual(line.pf_employer_eps, 1400.0)
        contract.write({'epf_amount': 2000.0})
        self.assertEqual(line.epf, 2000.0)

    def test_08_line_amounts_editable(self):
        self._contract(self.emp_in).write({'epf_amount': 2400.0})
        batch = self._calculated(self.cfg_in)
        line = self._line(batch, self.emp_in).with_user(self.officer_in)
        net = line.net
        with self.fake_attendance():
            line.write({'pf_employer_eps': 2500.0, 'pf_employer_epf': 500.0})
        self.assertEqual((line.pf_employer_eps, line.pf_employer_epf), (2500.0, 500.0))
        self.assertEqual((line.calc_pf_employer_eps, line.calc_pf_employer_epf), (1666.0, 734.0))
        self.assertIn('pf_employer_eps', line.manual_keys)
        codes = {l.code: l.total for l in line.sudo().payslip_id.line_ids}
        self.assertEqual((codes['PAYROLL_ER_EPS'], codes['PAYROLL_ER_EPF']), (2500.0, 500.0))
        self.assertEqual(line.net, net, "employer share typed 3,000 instead of 2,400: Net unchanged")
        self.assertTrue(line.sudo().change_log_ids.filtered(lambda l: l.field_name == 'pf_employer_eps'))
        with self.fake_attendance():
            line.write({'epf': 2000.0})
        self.assertEqual(line.epf, 2000.0)
        self.assertEqual(line.net, net + 400.0)
        with self.fake_attendance():
            batch.with_user(self.officer_in).action_calculate()
        self.assertEqual((line.epf, line.pf_employer_eps, line.pf_employer_epf), (2000.0, 2500.0, 500.0),
                         "kept on recalculation")
        with self.fake_attendance():
            line.action_reset_manual()
        self.assertEqual((line.epf, line.pf_employer_eps, line.pf_employer_epf), (2400.0, 1666.0, 734.0))
        # Dubai: not editable
        ae_batch = self._calculated(self.cfg_ae)
        ae = self._line(ae_batch, self.emp_ae).with_user(self.officer_ae)
        with self.assertRaises(UserError):
            ae.write({'pf_employer_eps': 10.0})

    def test_20_employer_contributions_india_only(self):
        """Employer EPS / EPF / ESI belong to India employees only (Country For Leave Model): changing the
        employee's country away from India clears them (and Monthly CTC = Wage); back to India brings the
        calculation back."""
        contract = self._contract(self.emp_in)
        contract.with_context(payroll_no_line_sync=True).write({'basic_salary': 20000.0, 'epf_amount': 2400.0})
        self.assertEqual((contract.employer_eps_amount, contract.employer_epf_amount), (1666.0, 734.0))
        contract.with_context(payroll_no_line_sync=True).write({'employer_eps_amount': 1700.0})
        self.assertTrue(contract.employer_pf_manual)
        self.emp_in.user_id.country = 'dubai'
        self.assertEqual((contract.employer_eps_amount, contract.employer_epf_amount, contract.employer_esi_amount),
                         (0.0, 0.0, 0.0), "not India: no Employer Contributions, even typed ones")
        self.assertFalse(contract.employer_pf_manual)
        self.assertEqual(contract.monthly_ctc, contract.wage)
        self.emp_in.user_id.country = 'india'
        self.assertEqual((contract.employer_eps_amount, contract.employer_epf_amount), (1666.0, 734.0))
        self.assertEqual(contract.monthly_ctc, contract.wage + 2400.0 + contract.employer_esi_amount)

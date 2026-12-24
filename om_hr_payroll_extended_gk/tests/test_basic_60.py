from odoo.tests import Form, tagged

from .common import CountryPayrollCase


@tagged('post_install', '-at_install', 'country_payroll', 'basic_60')
class TestBasicSixty(CountryPayrollCase):
    """India Basic Salary: 70% of the Wage while the Monthly CTC is up to 25,000 (unchanged), 60% of the
    Monthly CTC above it, on the contract (typed CTC or typed Wage) and the payslip; the PF stays on the
    PF wage cap of 25,000."""

    def _contract(self, employee):
        return employee.contract_ids[:1].with_context(payroll_no_line_sync=True)

    def _split(self, f):
        return (f.wage, f.basic_salary, f.other_allowance, f.epf_amount, f.monthly_ctc)

    def test_01_settings(self):
        settings = self.env['hr.payslip']._india_pf_settings()
        self.assertEqual((settings['india_basic_cap'], settings['india_basic_percent'],
                          settings['india_basic_percent_above']), (25000.0, 70.0, 60.0))
        self.assertEqual(self.env['res.config.settings'].default_get(['india_basic_percent_above'])
                         .get('india_basic_percent_above'), 60.0)
        self.env['ir.config_parameter'].sudo().set_param('om_hr_payroll.india_basic_percent_above', '55')
        self.assertEqual(self.env['hr.payslip']._india_pf_settings()['india_basic_percent_above'], 55.0)

    def test_02_ctc_up_to_threshold_keeps_70(self):
        with Form(self._contract(self.emp_in)) as f:
            f.monthly_ctc = 21000.0
            self.assertEqual(self._split(f), (18742.0, 13119.4, 5622.6, 1574.0, 21000.0))
            f.monthly_ctc = 25000.0                      # "up to 25,000": still 70% of the Wage
            self.assertEqual((f.wage, f.basic_salary), (23062.0, 16143.4))
            self.assertEqual(f.basic_salary, round(f.wage * 0.7, 2))

    def test_03_ctc_above_threshold_60(self):
        with Form(self._contract(self.emp_in)) as f:
            f.monthly_ctc = 25001.0
            self.assertEqual((f.basic_salary, f.monthly_ctc), (15000.6, 25001.0))
            f.monthly_ctc = 40000.0
            self.assertEqual(self._split(f), (37120.0, 24000.0, 13120.0, 2880.0, 40000.0))
            self.assertEqual((f.employer_eps_amount, f.employer_epf_amount), (2000.0, 880.0))
            # Basic above 25,000: PF still on the 25,000 cap
            f.monthly_ctc = 55200.0
            self.assertEqual(self._split(f), (52200.0, 33120.0, 19080.0, 3000.0, 55200.0))
            self.assertEqual((f.employer_eps_amount, f.employer_epf_amount), (2083.0, 917.0))
            f.monthly_ctc = 100000.0
            self.assertEqual(self._split(f), (97000.0, 60000.0, 37000.0, 3000.0, 100000.0))

    def test_04_typed_wage_gives_the_same_split(self):
        with Form(self._contract(self.emp_in)) as f:
            f.wage = 37120.0
            self.assertEqual(self._split(f), (37120.0, 24000.0, 13120.0, 2880.0, 40000.0))
            f.wage = 52200.0
            self.assertEqual(self._split(f), (52200.0, 33120.0, 19080.0, 3000.0, 55200.0))
            f.wage = 18742.0                             # back under the threshold: 70% of the Wage
            self.assertEqual(self._split(f), (18742.0, 13119.4, 5622.6, 1574.0, 21000.0))
        for wage in (23300.0, 30000.0, 37121.0, 45000.0, 80000.0):
            with Form(self._contract(self.emp_in)) as f:
                f.wage = wage
                self.assertGreater(f.monthly_ctc, 25000.0)
                self.assertEqual(f.basic_salary, round(f.monthly_ctc * 0.6, 2), wage)

    def test_05_stipend_above_threshold(self):
        stipend = self.env.ref('om_hr_payroll_extended_gk.structure_type_stipend')
        with Form(self._contract(self.emp_in)) as f:
            f.structure_type_id = stipend
            f.wage = 45000.0                             # no Employer Contributions: Monthly CTC = Wage
            self.assertEqual((f.basic_salary, f.epf_amount, f.monthly_ctc), (27000.0, 0.0, 45000.0))

    def test_06_payslip_basic_and_pf(self):
        contract = self._contract(self.emp_in)
        with Form(contract) as f:
            f.monthly_ctc = 55200.0
        self.assertEqual((contract.basic_salary, contract.epf_amount), (33120.0, 3000.0))
        low = self._contract(self.emp_in_low)
        with Form(low) as f:
            f.monthly_ctc = 21000.0
        self.assertEqual(low.basic_salary, 13119.4)
        batch = self._calculated(self.cfg_in)
        hi = self._line(batch, self.emp_in)
        self.assertEqual((hi.basic, hi.pf_wage, hi.epf, hi.pf_employer_eps, hi.pf_employer_epf),
                         (33120.0, 25000.0, 3000.0, 2083.0, 917.0))
        slip = hi.payslip_id
        by_code = {l.code: l.total for l in slip.line_ids}
        self.assertEqual((by_code['BASIC'], by_code['EPF']), (33120.0, -3000.0))
        self.assertEqual((slip.pf_basic, slip.pf_basic_source, slip.pf_epf_amount), (33120.0, 'contract', 3000.0))
        self.assertEqual(by_code['GROSS'], 52200.0)
        lo = self._line(batch, self.emp_in_low)
        self.assertEqual(lo.basic, 13119.4, "up to 25,000: unchanged")

    def test_07_payslip_lop_month(self):
        """Monthly CTC above 25,000 with Loss of Pay that takes Salary After LOP below 25,000: the LOP rule
        (70% of Salary After LOP) when it is lower than the contract Basic."""
        contract = self._contract(self.emp_in)
        with Form(contract) as f:
            f.monthly_ctc = 27100.0
        self.assertEqual(contract.basic_salary, 16260.0)
        self.worked_overrides = {self.emp_in.id: {'late': 2.0}}
        batch = self._calculated(self.cfg_in)
        line = self._line(batch, self.emp_in)
        self.assertTrue(line.lop_amount)
        after_lop = contract.wage - line.lop_amount
        self.assertEqual(line.basic, min(16260.0, round(after_lop * 0.7, 2)))

    def test_08_payslip_heavy_lop_month(self):
        """Heavy Loss of Pay: the month's Basic drops with it (70% of Salary After LOP), as before."""
        contract = self._contract(self.emp_in)
        with Form(contract) as f:
            f.monthly_ctc = 27100.0
        self.worked_overrides = {self.emp_in.id: {'late': 12.0}}
        batch = self._calculated(self.cfg_in)
        line = self._line(batch, self.emp_in)
        self.assertGreater(contract.wage, line.lop_amount)
        self.assertLess(line.basic, 16260.0)
        self.assertEqual(line.basic, round((contract.wage - line.lop_amount) * 0.7, 2))

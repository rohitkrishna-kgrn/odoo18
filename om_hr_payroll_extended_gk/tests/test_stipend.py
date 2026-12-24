from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form, tagged

from .common import CountryPayrollCase


@tagged('post_install', '-at_install', 'country_payroll', 'stipend')
class TestStipend(CountryPayrollCase):
    """Salary Structure Type "Stipend" (No Deductions): the contract, the employee and the payroll carry
    no deductions and no Employer Contributions; Loss of Pay for absence still applies."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.stipend = cls.env.ref('om_hr_payroll_extended_gk.structure_type_stipend')
        cls.employee_type = cls.env.ref('hr_contract.structure_type_employee')

    def _deductions(self, contract):
        return tuple(contract[f] for f in ('epf_amount', 'esi_amount', 'pt_amount', 'tds_amount',
                                           'other_deduction', 'employer_eps_amount', 'employer_epf_amount',
                                           'employer_esi_amount'))

    def test_01_stipend_type_exists(self):
        self.assertEqual(self.stipend.name, 'Stipend')
        self.assertTrue(self.stipend.no_deductions)
        self.assertFalse(self.employee_type.no_deductions)

    def test_02_switching_to_stipend_clears_every_deduction(self):
        contract = self.emp_in_low.contract_ids[:1]
        contract.sudo().write({'epf_amount': 1800.0, 'pt_amount': 200.0, 'tds_amount': 500.0,
                               'other_deduction': 300.0})
        self.assertTrue(contract.esi_amount, "fixture: India 20k wage is within the ESI limit")
        contract.write({'structure_type_id': self.stipend.id})
        self.assertTrue(contract.is_stipend)
        self.assertEqual(self._deductions(contract), (0.0,) * 8)
        self.assertFalse(contract.epf_manual or contract.esi_manual or contract.employer_pf_manual
                         or contract.employer_esi_manual)
        self.assertEqual(contract.monthly_ctc, contract.wage, "no Employer Contributions: CTC = Wage")
        # a new Basic / Wage keeps them at 0
        contract.write({'basic_salary': 15000.0, 'wage': 20000.0})
        self.assertEqual(self._deductions(contract), (0.0,) * 8)
        # typing a deduction is refused
        for field in ('epf_amount', 'esi_amount', 'pt_amount', 'tds_amount', 'other_deduction'):
            with self.assertRaises(ValidationError):
                with self.env.cr.savepoint():
                    contract.write({field: 100.0})
        # back to Employee: PF is calculated again from the Basic
        contract.write({'structure_type_id': self.employee_type.id})
        self.assertFalse(contract.is_stipend)
        self.assertTrue(contract.epf_amount)

    def test_00_stipend_is_never_the_default_type(self):
        self.assertFalse(self.stipend.country_id, "a country would make Stipend the default of that country")
        for company in (self.co_ae, self.co_in):
            contract = self.env['hr.contract'].create({
                'name': 'Default type', 'employee_id': self.emp_in.id, 'company_id': company.id,
                'struct_id': self.structure.id, 'wage': 1000.0})
            self.assertNotEqual(contract.structure_type_id, self.stipend)

    def test_03_new_stipend_contract_and_form(self):
        contract = self.emp_in_low.contract_ids[:1]
        with Form(contract) as f:
            f.pt_amount = 200.0
            f.structure_type_id = self.stipend
            self.assertEqual((f.pt_amount, f.epf_amount, f.esi_amount, f.employer_esi_amount), (0.0, 0.0, 0.0, 0.0))
            f.monthly_ctc = 15000.0
            self.assertEqual(f.wage, 15000.0, "Stipend: Wage = Monthly CTC (no Employer Contributions)")
        with self.assertRaises(ValidationError):
            self.env['hr.contract'].create({
                'name': 'Stipend with PT', 'employee_id': self.emp_in.id, 'company_id': self.co_in.id,
                'struct_id': self.structure.id, 'wage': 10000.0, 'structure_type_id': self.stipend.id,
                'pt_amount': 200.0})

    def test_04_employee_shows_stipend(self):
        contract = self.emp_in_low.contract_ids[:1]
        contract.write({'structure_type_id': self.stipend.id})
        self.emp_in_low.invalidate_recordset()
        if self.emp_in_low.contract_id == contract:
            self.assertTrue(self.emp_in_low.is_stipend)
            self.assertEqual(self.emp_in_low.contract_structure_type_id, self.stipend)

    def test_05_payroll_deducts_nothing_but_lop(self):
        contract = self.emp_in_low.contract_ids[:1]
        contract.sudo().write({'epf_amount': 1800.0, 'pt_amount': 200.0, 'other_deduction': 300.0})
        batch = self._calculated(self.cfg_in)
        line = self._line(batch, self.emp_in_low)
        self.assertTrue(line.epf and line.esi and line.other_deductions, "fixture: deductions before")
        with self.fake_attendance():
            line.with_user(self.officer_in).write({'slip_adhoc': 400.0, 'work_from_home': True})
            contract.write({'structure_type_id': self.stipend.id})   # refreshes the open line
        line.invalidate_recordset()
        self.assertTrue(line.is_stipend)
        self.assertEqual((line.epf, line.esi, line.other_deductions, line.wfh_deduction, line.slip_adhoc,
                          line.pf_employer_eps, line.pf_employer_epf, line.esi_employer),
                         (0.0,) * 8)
        slip = line.payslip_id
        ded = slip.line_ids.filtered(lambda l: l.category_id.code == 'DED' and round(l.total, 2)
                                     and l.code not in ('LOP', 'LATE_LOGIN_DED', 'SICK_HALF_PAY'))
        self.assertFalse(ded, "Stipend payslip: no deduction lines but Loss of Pay")
        self.assertFalse(slip.line_ids.filtered(lambda l: l.code.startswith('PAYROLL_ER_') and l.total))
        self.assertAlmostEqual(line.net, line.gross - line.lop_amount, places=2)
        self.assertAlmostEqual(line.net, slip.line_ids.filtered(lambda l: l.code == 'NET').total, places=2)
        # nothing can be typed
        for vals in ({'slip_pt': 100.0}, {'slip_adhoc': 50.0}, {'other_deductions': 10.0},
                     {'work_from_home': True}, {'pf_esi_entry': 'manual'}, {'contract_pt': 200.0}):
            with self.assertRaises(UserError, msg=str(vals)):
                with self.env.cr.savepoint():
                    line.with_user(self.officer_in).write(vals)

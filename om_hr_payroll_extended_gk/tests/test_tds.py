from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import CountryPayrollCase


@tagged('post_install', '-at_install', 'country_payroll', 'tds')
class TestTds(CountryPayrollCase):
    """Contract > Monthly Deductions > TDS: India employees only, and only when an amount is filled
    in; deducted by the payroll (its own TDS payslip line) and printed on the payslip."""

    def _html(self, slip):
        html = self.env['ir.actions.report']._render_qweb_html('om_hr_payroll.report_payslip', slip.ids)[0]
        return html.decode() if isinstance(html, bytes) else html

    def test_01_india_tds_deducted_and_printed(self):
        batch = self._calculated(self.cfg_in)
        line = self._line(batch, self.emp_in)
        before = line.net
        self.assertEqual((line.contract_tds, line.slip_tds), (0.0, 0.0))
        self.assertFalse(line.payslip_id.line_ids.filtered(lambda l: l.code == 'TDS'),
                         "no TDS amount on the contract: no TDS line")

        contract = self.emp_in.contract_ids[:1]
        with self.fake_attendance():
            contract.write({'tds_amount': 1500.0})        # refreshes the open line + its payslip
        line.invalidate_recordset()
        self.assertEqual(line.contract_tds, 1500.0)
        self.assertEqual(line.slip_tds, 1500.0)
        self.assertAlmostEqual(line.net, before - 1500.0, places=2)
        slip = line.payslip_id
        tds = slip.line_ids.filtered(lambda l: l.code == 'TDS')
        self.assertEqual(tds.total, -1500.0)
        self.assertEqual(tds.category_id.code, 'DED')
        self.assertAlmostEqual(line.net, slip.line_ids.filtered(lambda l: l.code == 'NET').total, places=2)
        html = self._html(slip)
        self.assertIn('TDS', html)
        self.assertIn('1,500.00', html)

        # a contract change refreshes the open line and its payslip
        with self.fake_attendance():
            contract.write({'tds_amount': 2000.0})
        line.invalidate_recordset()
        self.assertEqual((line.contract_tds, line.slip_tds), (2000.0, 2000.0))
        # emptied again: the TDS line disappears
        with self.fake_attendance():
            contract.write({'tds_amount': 0.0})
        line.invalidate_recordset()
        self.assertEqual(line.slip_tds, 0.0)
        self.assertFalse(line.payslip_id.line_ids.filtered(lambda l: l.code == 'TDS' and l.total))

    def test_02_dubai_never_has_tds(self):
        contract = self.emp_ae.contract_ids[:1]
        contract.sudo().with_context(payroll_no_line_sync=True).write({'tds_amount': 900.0})
        batch = self._calculated(self.cfg_ae)
        line = self._line(batch, self.emp_ae)
        self.assertEqual(line.slip_tds, 0.0)
        self.assertFalse(line.payslip_id.line_ids.filtered(lambda l: l.code == 'TDS'))
        self.assertNotIn('>TDS<', self._html(line.payslip_id))
        with self.assertRaises(UserError):
            line.write({'slip_tds': 100.0})

    def test_03_sheet_column_india_only(self):
        from ..models.payroll_line import SHEET_COLUMNS, SHEET_PF_ONLY
        col = [c for c in SHEET_COLUMNS if c[0] == 'slip_tds']
        self.assertEqual(col[0][5], 'india')
        self.assertIn('slip_tds', SHEET_PF_ONLY)

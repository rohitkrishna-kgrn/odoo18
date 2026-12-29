from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """The payslip's Leave Balance is now kept on the payroll line (Consolidated Sheet columns): fill it on the
    existing lines from Leave, as their payslips printed it so far. Submitted / approved ones stay as filled."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    for line in env['payroll.country.line'].search([('is_live', '=', True)]):
        line._system_write(line._leave_balance_vals())

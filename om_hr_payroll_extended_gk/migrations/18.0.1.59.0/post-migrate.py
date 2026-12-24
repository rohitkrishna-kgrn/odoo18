import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

EDITABLE = ('draft', 'calculated', 'rejected', 'resubmit')


def migrate(cr, version):
    """The payslip's Employer Contributions box prints the contract's Employer EPS / EPF / ESI: payroll lines
    keep a copy. Open payrolls take the contract's; approved ones the amounts their payroll used."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    lines = env['payroll.country.line'].with_context(active_test=False).search([])
    for line in lines:
        if line.batch_id.state in EDITABLE:
            c = line.contract_id
            vals = (c.employer_eps_amount, c.employer_epf_amount, c.employer_esi_amount)
        else:
            vals = (line.pf_employer_eps, line.pf_employer_epf, line.esi_employer)
        cr.execute("UPDATE payroll_country_line SET contract_er_eps = %s, contract_er_epf = %s, contract_er_esi = %s "
                   "WHERE id = %s", tuple(v or 0.0 for v in vals) + (line.id,))
    lines.invalidate_recordset(['contract_er_eps', 'contract_er_epf', 'contract_er_esi'])
    _logger.info("Employer Contributions copied to %s payroll lines", len(lines))

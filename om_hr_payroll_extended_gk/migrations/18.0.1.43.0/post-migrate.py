import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Employee Provident Fund / Employer EPS / EPF now come from the Basic Salary field (12% /
    8.33% / 3.67%, Basic up to 25,000). Running India contracts that carry an Employee PF get the
    calculated amounts (their old Employee PF was a fixed figure India Payroll never deducted)."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    contracts = env['hr.contract'].search([('state', 'in', ('draft', 'open')), ('epf_amount', '>', 0)])
    for contract in contracts.filtered(lambda c: c.country_for_leave == 'india'):
        epf, eps, er_epf = contract._pf_formula(epf_amount=1.0)
        old = (contract.epf_amount, contract.employer_eps_amount, contract.employer_epf_amount)
        contract.with_context(payroll_no_line_sync=True).write({
            'epf_amount': epf, 'employer_eps_amount': eps, 'employer_epf_amount': er_epf,
            'epf_manual': False, 'employer_pf_manual': False})
        _logger.info("contract %s (%s): Employee PF / EPS / EPF %s -> %s", contract.id,
                     contract.employee_id.name, old, (epf, eps, er_epf))

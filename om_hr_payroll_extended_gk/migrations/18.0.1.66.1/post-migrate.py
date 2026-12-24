import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Employer ESI: of the two Monthly CTCs a rounded-up ESI can fit (e.g. 40,000 / 40,001), the lower one
    is now taken. Recalculate the calculated (not typed) Employee / Employer ESI of the running India
    contracts so their Monthly CTC matches the CTC their Wage was worked out from."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    cfg = env['payroll.country']._india_config()
    contracts = env['hr.contract'].search([('state', 'in', ('open', 'draft'))]).filtered(
        lambda c: c.country_for_leave == 'india' and not c.is_stipend and c.esi_amount)
    for contract in contracts:
        old = (contract.esi_amount, contract.employer_esi_amount, contract.monthly_ctc)
        if not contract.esi_manual:
            esi = contract._esi_formula(cfg)
            if esi and round(esi - contract.esi_amount, 2):
                contract.write({'esi_amount': esi, 'esi_manual': False})
        if not contract.employer_esi_manual:
            employer = contract._employer_esi_formula(cfg)
            if round(employer - contract.employer_esi_amount, 2):
                contract.write({'employer_esi_amount': employer, 'employer_esi_manual': False})
        new = (contract.esi_amount, contract.employer_esi_amount, contract.monthly_ctc)
        if new != old:
            _logger.info("ESI recalculated: contract %s (ESI, Employer ESI, CTC) %s -> %s", contract.id, old, new)

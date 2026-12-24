import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Basic Salary = 60% of the Monthly CTC above 25,000: re-split the running India contracts whose
    Monthly CTC is above the threshold and whose Basic is still the old automatic 70% split (a Basic
    typed by hand is left alone). The Monthly CTC is kept; the Wage follows from it (Wage = CTC -
    Employer Contributions of the new Basic) and Other Allowance takes the rest."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    settings = env['hr.payslip']._india_pf_settings()
    contracts = env['hr.contract'].search([('state', 'in', ('open', 'draft'))])
    for contract in contracts.filtered(lambda c: c.country_for_leave == 'india'):
        ctc = contract.monthly_ctc
        if not contract._india_ctc_above_threshold(ctc, settings):
            continue
        old_auto = contract._india_basic_of_wage(contract.wage, settings)
        basic = contract._india_basic_of_ctc(ctc, settings)
        if round((contract.basic_salary or 0.0) - old_auto, 2):
            _logger.info("Basic 60%%: contract %s skipped (Basic %s is not the 70%% split %s)",
                         contract.id, contract.basic_salary, old_auto)
            continue
        wage = contract._wage_from_ctc(ctc)
        fixed = sum(contract[f] or 0.0 for f in ('hra', 'da', 'travel_allowance', 'medical_allowance'))
        old = (contract.wage, contract.basic_salary, contract.other_allowance)
        contract.write({'wage': wage, 'basic_salary': basic,
                        'other_allowance': max(round(wage - basic - fixed, 2), 0.0)})
        _logger.info("Basic 60%%: contract %s CTC %s: wage/basic/other %s -> %s (CTC now %s)", contract.id, ctc,
                     old, (contract.wage, contract.basic_salary, contract.other_allowance), contract.monthly_ctc)

import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

EDITABLE = ('draft', 'calculated', 'rejected', 'resubmit')


def migrate(cr, version):
    """Contract ESI now comes from the Monthly CTC (0.75% / 3.25% of it, when it is within the ESI limit), not
    the Wage: recompute Employee ESI (unless typed), Employer ESI (unless typed) and the Monthly CTC; open
    payroll lines take the new figures. The Wage is unchanged."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    Contract = env['hr.contract'].with_context(active_test=False, payroll_no_line_sync=True)
    contracts = Contract.search([])
    before = {c.id: (c.esi_amount, c.employer_esi_amount, c.monthly_ctc) for c in contracts}
    env.add_to_compute(Contract._fields['esi_amount'], contracts.filtered(lambda c: not c.esi_manual))
    contracts.flush_recordset(['esi_amount'])
    env.add_to_compute(Contract._fields['employer_esi_amount'], contracts.filtered(lambda c: not c.employer_esi_manual))
    contracts.flush_recordset(['employer_esi_amount'])
    env.add_to_compute(Contract._fields['monthly_ctc'], contracts)
    contracts.flush_recordset(['monthly_ctc'])
    changed = contracts.filtered(lambda c: before[c.id] != (c.esi_amount, c.employer_esi_amount, c.monthly_ctc))
    for c in changed:
        _logger.info("contract %s (%s): ESI %s/%s CTC %s -> ESI %s/%s CTC %s", c.id, c.employee_id.name,
                     *before[c.id], c.esi_amount, c.employer_esi_amount, c.monthly_ctc)
    lines = env['payroll.country.line'].with_context(active_test=False).search([])
    open_lines = lines.filtered(lambda l: l.batch_id.state in EDITABLE)
    for line in open_lines:
        c = line.contract_id
        cr.execute("UPDATE payroll_country_line SET contract_ctc = %s, contract_esi = %s, contract_er_eps = %s, "
                   "contract_er_epf = %s, contract_er_esi = %s WHERE id = %s",
                   (c.monthly_ctc, c.esi_amount, c.employer_eps_amount, c.employer_epf_amount,
                    c.employer_esi_amount, line.id))
    lines.invalidate_recordset(['contract_ctc', 'contract_esi', 'contract_er_eps', 'contract_er_epf',
                                'contract_er_esi'])
    _logger.info("ESI from the Monthly CTC: %s contracts, %s changed (%s with ESI now); %s open payroll lines "
                 "refreshed", len(contracts), len(changed), len(contracts.filtered('esi_amount')), len(open_lines))

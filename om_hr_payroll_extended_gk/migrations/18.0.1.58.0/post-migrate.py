import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

EDITABLE = ('draft', 'calculated', 'rejected', 'resubmit')


def migrate(cr, version):
    """Contracts get an Employer ESI (3.25% of the Wage when the employee is eligible for ESI), counted in
    the Monthly CTC: recompute both; open payroll lines take the new Monthly CTC. The Wage is unchanged."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    Contract = env['hr.contract'].with_context(active_test=False, payroll_no_line_sync=True)
    contracts = Contract.search([])
    env.add_to_compute(Contract._fields['employer_esi_amount'], contracts)
    contracts.flush_recordset(['employer_esi_amount'])
    env.add_to_compute(Contract._fields['monthly_ctc'], contracts)
    contracts.flush_recordset(['monthly_ctc'])
    lines = env['payroll.country.line'].with_context(active_test=False).search([])
    open_lines = lines.filtered(lambda l: l.batch_id.state in EDITABLE)
    for line in open_lines:
        cr.execute("UPDATE payroll_country_line SET contract_ctc = %s WHERE id = %s",
                   (line.contract_id.monthly_ctc, line.id))
    lines.invalidate_recordset(['contract_ctc'])
    _logger.info("Employer ESI on %s contracts (%s with Employer ESI); Monthly CTC refreshed on %s open payroll "
                 "lines", len(contracts), len(contracts.filtered('employer_esi_amount')), len(open_lines))

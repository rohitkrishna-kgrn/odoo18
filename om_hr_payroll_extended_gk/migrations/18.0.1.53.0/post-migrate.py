import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Contract ESI is now calculated (0.75% of the wage within the ESI limit, India): fill it on every
    contract. India Payroll no longer needs it to apply ESI."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    Contract = env['hr.contract'].with_context(active_test=False, payroll_no_line_sync=True)
    contracts = Contract.search([])
    env.add_to_compute(Contract._fields['esi_amount'], contracts)
    contracts.flush_recordset(['esi_amount'])
    _logger.info("ESI amount recalculated on %s contracts (%s with ESI)", len(contracts),
                 len(contracts.filtered('esi_amount')))

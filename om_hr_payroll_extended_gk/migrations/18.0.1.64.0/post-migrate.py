import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """ESI toggle: decide (and lock) the current contribution period for every running India contract."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    env['hr.contract']._cron_esi_period()
    periods = env['hr.employee.esi.period'].search([])
    _logger.info("ESI periods decided: %s applicable, %s not applicable",
                 len(periods.filtered('applicable')), len(periods.filtered(lambda p: not p.applicable)))

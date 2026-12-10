# -*- coding: utf-8 -*-
from datetime import timedelta

from odoo import api, fields, models


class EinvV2ApiLog(models.Model):
    """One row per API call, kept 90 days: what came in and what went back."""
    _name = "einv.v2.api.log"
    _description = "Einvoicing V2 API Log"
    _order = "id desc"
    _rec_name = "endpoint"

    endpoint = fields.Char(readonly=True, index=True)
    method = fields.Char(readonly=True)
    status_code = fields.Integer(string="HTTP Status", readonly=True, index=True)
    success = fields.Boolean(readonly=True)
    reference = fields.Char(string="Record", readonly=True, index=True,
                            help="The order / invoice number or product code the call was about.")
    error = fields.Text(readonly=True)
    request_body = fields.Text(readonly=True)
    response_body = fields.Text(readonly=True)
    remote_addr = fields.Char(string="From IP", readonly=True)
    duration_ms = fields.Integer(string="Duration (ms)", readonly=True)

    @api.model
    def _cron_purge(self, days=90):
        self.sudo().search([("create_date", "<", fields.Datetime.now() - timedelta(days=days))]).unlink()

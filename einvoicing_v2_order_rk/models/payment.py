# -*- coding: utf-8 -*-
from odoo import api, fields, models


class EinvV2Payment(models.Model):
    """A payment received against a V2 invoice, sent by the middleware."""
    _name = "einv.v2.payment"
    _description = "Einvoicing V2 Payment"
    _order = "payment_date desc, id desc"

    invoice_id = fields.Many2one("einv.v2.invoice", required=True, ondelete="cascade", index=True, readonly=True)
    order_id = fields.Many2one(related="invoice_id.order_id", store=True, index=True)
    reference = fields.Char(readonly=True, index=True,
                            help="The middleware's payment reference. Sending the same "
                                 "reference again for the same invoice is ignored.")
    payment_date = fields.Date(readonly=True, default=fields.Date.context_today)
    amount = fields.Monetary(readonly=True)
    currency_id = fields.Many2one(related="invoice_id.currency_id")
    method = fields.Char(readonly=True)
    notes = fields.Text(readonly=True)
    # A reversal is its own payment row with a negative amount, pointing at the
    # payment it undoes. Nothing is deleted, so the money trail stays complete
    # and the invoice's paid / due figures correct themselves.
    is_reversal = fields.Boolean(string="Reversal", readonly=True, index=True)
    reversal_of_id = fields.Many2one("einv.v2.payment", string="Reverses", readonly=True, index=True,
                                     ondelete="restrict")
    reversal_ids = fields.One2many("einv.v2.payment", "reversal_of_id", string="Reversals", readonly=True)
    reversed = fields.Boolean(compute="_compute_reversed", store=True, string="Reversed")
    received_at = fields.Datetime(default=fields.Datetime.now, readonly=True)
    raw_payload = fields.Json(string="Payload", readonly=True, groups="einvoicing_v2_order_rk.group_admin")

    _sql_constraints = [
        ("reference_per_invoice_unique", "unique(invoice_id, reference)",
         "This payment reference is already recorded on the invoice."),
    ]

    @api.depends("reversal_ids")
    def _compute_reversed(self):
        for pay in self:
            pay.reversed = bool(pay.reversal_ids)

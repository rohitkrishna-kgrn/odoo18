# -*- coding: utf-8 -*-
from odoo import api, fields, models

from .order import EPS, PAYMENT_STATUS

INVOICE_STATE = [
    ("draft", "Draft"),
    ("issued", "Issued"),
    ("cancelled", "Cancelled"),
]


class EinvV2Invoice(models.Model):
    """An invoice raised by the middleware against a V2 order.

    It is a plain record with no Accounting entries, read-only in Odoo. It
    counts as paid once its payments cover its total.
    """
    _name = "einv.v2.invoice"
    _description = "Einvoicing V2 Invoice"
    _inherit = ["mail.thread"]
    _order = "invoice_date desc, id desc"

    name = fields.Char(string="Invoice Number", required=True, readonly=True, index=True, tracking=True)
    external_id = fields.Char(string="Middleware ID", readonly=True, index=True)
    order_id = fields.Many2one("einv.v2.order", required=True, ondelete="restrict", index=True,
                               readonly=True, tracking=True)
    customer_name = fields.Char(related="order_id.customer_name", store=True)
    invoice_date = fields.Date(readonly=True)
    due_date = fields.Date(readonly=True)
    status = fields.Selection(INVOICE_STATE, default="issued", readonly=True, tracking=True)
    currency_id = fields.Many2one("res.currency", readonly=True,
                                  default=lambda self: self.env.company.currency_id)
    amount_untaxed = fields.Monetary(string="Untaxed", readonly=True)
    amount_tax = fields.Monetary(string="Tax", readonly=True)
    amount_total = fields.Monetary(string="Total", readonly=True, tracking=True)
    payment_ids = fields.One2many("einv.v2.payment", "invoice_id", readonly=True)
    amount_paid = fields.Monetary(compute="_compute_payment", store=True, string="Paid")
    amount_due = fields.Monetary(compute="_compute_payment", store=True, string="Due")
    payment_state = fields.Selection(PAYMENT_STATUS, compute="_compute_payment", store=True,
                                     string="Payment Status", tracking=True)
    paid_date = fields.Date(compute="_compute_payment", store=True, string="Paid On")
    notes = fields.Text(readonly=True)
    received_at = fields.Datetime(string="First Received", default=fields.Datetime.now, readonly=True)
    last_synced_at = fields.Datetime(string="Last Update", readonly=True)
    raw_payload = fields.Json(string="Last Payload", readonly=True, groups="einvoicing_v2_order_rk.group_admin")

    _sql_constraints = [
        ("name_unique", "unique(name)", "An invoice with this number already exists."),
    ]

    @api.depends("amount_total", "payment_ids.amount", "payment_ids.payment_date")
    def _compute_payment(self):
        for inv in self:
            paid = sum(inv.payment_ids.mapped("amount"))
            inv.amount_paid = paid
            inv.amount_due = max(inv.amount_total - paid, 0.0)
            fully = paid > EPS and paid >= inv.amount_total - EPS
            inv.payment_state = "paid" if fully else ("partial" if paid > EPS else "not_paid")
            dates = [d for d in inv.payment_ids.filtered(lambda p: not p.is_reversal).mapped("payment_date") if d]
            inv.paid_date = max(dates) if fully and dates else False

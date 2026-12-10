# -*- coding: utf-8 -*-
from odoo import api, fields, models


def normalise(value):
    """Matching key: case-insensitive, whitespace collapsed."""
    return " ".join(str(value or "").split()).upper() or False


class EinvV2Product(models.Model):
    """The V2 product catalogue, fed by the eInvoicing middleware.

    Separate from Odoo's own products on purpose. A product is matched by its
    code, or by its name when it has no code. It is created the first time it
    is seen and reused every time after that.
    """
    _name = "einv.v2.product"
    _description = "Einvoicing V2 Product"
    _order = "name, id"

    name = fields.Char(required=True, readonly=True)
    code = fields.Char(string="Product Code", readonly=True, index=True)
    code_key = fields.Char(compute="_compute_keys", store=True, index=True)
    name_key = fields.Char(compute="_compute_keys", store=True, index=True)
    description = fields.Text(readonly=True)
    uom = fields.Char(string="Unit", readonly=True)
    unit_price = fields.Float(string="Unit Price", digits="Product Price", readonly=True,
                              help="The price the product was first seen at.")
    tax_rate = fields.Float(string="Tax %", readonly=True)
    active = fields.Boolean(default=True, readonly=True)
    first_seen = fields.Datetime(default=fields.Datetime.now, readonly=True)
    last_seen = fields.Datetime(default=fields.Datetime.now, readonly=True)
    line_ids = fields.One2many("einv.v2.order.line", "product_id", readonly=True)
    order_count = fields.Integer(compute="_compute_order_count", string="Orders")

    _sql_constraints = [
        ("code_key_unique", "unique(code_key)", "A V2 product with this code already exists."),
    ]

    @api.depends("code", "name")
    def _compute_keys(self):
        for rec in self:
            rec.code_key = normalise(rec.code)
            rec.name_key = normalise(rec.name)

    def _compute_order_count(self):
        for rec in self:
            rec.order_count = len(rec.line_ids.mapped("order_id"))

    def action_view_orders(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.name,
            "res_model": "einv.v2.order",
            "view_mode": "list,form",
            "domain": [("id", "in", self.line_ids.mapped("order_id").ids)],
        }

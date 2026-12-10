# -*- coding: utf-8 -*-
from odoo import _, api, fields, models

API_PREFIX = "/api/einvoicing-v2"


class EinvV2ApiSettings(models.TransientModel):
    """Configuration > API Access: the token the platform puts in its env."""
    _name = "einv.v2.api.settings"
    _description = "Einvoicing V2 API Access"

    token = fields.Char(string="API Token", compute="_compute_values")
    base_url = fields.Char(string="API Base URL", compute="_compute_values")
    endpoints_html = fields.Html(compute="_compute_values", sanitize=False)

    @api.depends_context("uid")
    def _compute_values(self):
        api_model = self.env["einv.v2.api"]
        base = (self.env["ir.config_parameter"].sudo().get_param("web.base.url") or "").rstrip("/")
        rows = [
            ("GET", "/ping", _("Check the token")),
            ("POST", "/products", _("Create or reuse products")),
            ("GET", "/products?code=...", _("Read a product")),
            ("POST", "/orders", _("Create or update an order with its lines")),
            ("POST", "/renewals", _("Create or update a renewal order")),
            ("POST", "/packs", _("Create or update an add-on pack order")),
            ("POST", "/upgrades", _("Create or update an upgrade order")),
            ("POST", "/migrations", _("Create or update a migration order")),
            ("GET", "/orders?order_number=...", _("Read an order")),
            ("POST", "/invoices", _("Create or update an invoice on an order")),
            ("GET", "/invoices?invoice_number=...", _("Read an invoice")),
            ("POST", "/payments", _("Record a payment / mark an invoice paid")),
            ("POST", "/payments/reverse", _("Reverse a payment (refund / chargeback)")),
            ("POST", "/gap-assessments", _("Create or update a gap assessment (delivery stays Odoo's)")),
            ("GET", "/gap-assessments?reference=...", _("Read a gap assessment")),
            ("POST", "/projects", _("Create or update a connector project (delivery stays Odoo's)")),
            ("GET", "/projects?reference=...", _("Read a connector project")),
        ]
        html = "<table class='table table-sm'><tbody>" + "".join(
            "<tr><td><code>%s</code></td><td><code>%s%s%s</code></td><td>%s</td></tr>"
            % (m, base, API_PREFIX, p, d) for m, p, d in rows) + "</tbody></table>"
        for rec in self:
            rec.token = api_model._get_token()
            rec.base_url = base + API_PREFIX
            rec.endpoints_html = html

    def action_regenerate_token(self):
        self.env["einv.v2.api"]._set_new_token()
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "view_mode": "form",
            "target": "inline",
            "res_id": self.create({}).id,
        }

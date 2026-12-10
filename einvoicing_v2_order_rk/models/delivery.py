# -*- coding: utf-8 -*-
"""Gap assessments and connector projects sold through the eInvoicing platform.

Unlike orders, these records are shared. The middleware owns the commercial
and customer facts (the entity, the order and invoice, the service line, and
`status` sold / cancelled) and resends the whole record whenever anything
upstream changes. KGRN's consultants own the delivery (stage, consultant,
dates, notes, ERP details). A resync refreshes the first set and never touches
the second, so a live project can never be reset by the integration.
"""
from odoo import _, api, fields, models
from odoo.exceptions import UserError

COMMERCIAL_STATUS = [("sold", "Sold"), ("cancelled", "Cancelled")]
ERP_SYSTEMS = [
    ("odoo", "Odoo"),
    ("zoho", "Zoho"),
    ("quickbooks", "QuickBooks"),
    ("business_central", "Business Central"),
]
STAGE_APPLIES = [("gap", "Gap Assessments"), ("project", "Projects"), ("both", "Both")]

# Written by the middleware only. Users editing them in Odoo get an error.
COMMERCIAL_FIELDS = {
    "name", "status", "order_id", "order_number", "invoice_id", "invoice_number",
    "application_ref", "group_ref", "subscription_ref",
    "entity_legal_name", "entity_trn", "entity_peppol_id", "entity_trade_licence",
    "entity_nature_of_business", "entity_address", "contact_name", "contact_designation",
    "contact_email", "contact_phone", "emaratax_email", "plan",
    "product_id", "service_code", "service_name", "service_quantity", "service_unit_price",
    "service_tax_rate", "service_subtotal", "service_tax_amount", "service_total", "currency_id",
    "erp_system", "raw_payload", "received_at", "last_synced_at", "cancelled_at",
}


class EinvV2DeliveryStage(models.Model):
    """The consultants' own delivery lifecycle. Odoo-side only: the middleware
    never sets it, and it is configurable without touching code."""
    _name = "einv.v2.delivery.stage"
    _description = "Einvoicing V2 Delivery Stage"
    _order = "sequence, id"

    name = fields.Char(required=True, translate=True)
    code = fields.Char(required=True, help="Returned to the middleware as delivery_status.")
    applies_to = fields.Selection(STAGE_APPLIES, required=True, default="both")
    sequence = fields.Integer(default=10)
    fold = fields.Boolean(string="Folded in Kanban")
    is_done = fields.Boolean(string="Delivered", help="Work in this stage is finished.")
    active = fields.Boolean(default=True)

    _sql_constraints = [
        ("code_applies_unique", "unique(code, applies_to)", "This stage code is already used."),
    ]


class EinvV2DeliveryMixin(models.AbstractModel):
    _name = "einv.v2.delivery.mixin"
    _description = "Einvoicing V2 Delivery Record"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "received_at desc, id desc"
    _stage_kind = None  # "gap" or "project"

    # ---------------------------------------------- commercial (middleware)
    name = fields.Char(string="Reference", required=True, readonly=True, index=True, copy=False)
    status = fields.Selection(COMMERCIAL_STATUS, default="sold", required=True, readonly=True,
                              tracking=True, index=True,
                              help="Set by the middleware: Sold, or Cancelled when the sale was undone.")
    order_id = fields.Many2one("einv.v2.order", string="Order", readonly=True, index=True, ondelete="restrict")
    order_number = fields.Char(readonly=True)
    invoice_id = fields.Many2one("einv.v2.invoice", string="Invoice", readonly=True, index=True,
                                 ondelete="restrict")
    invoice_number = fields.Char(readonly=True)
    invoice_payment_state = fields.Selection(related="invoice_id.payment_state", string="Invoice Payment")
    application_ref = fields.Char(string="Application Ref.", readonly=True, index=True)
    group_ref = fields.Char(string="Group ID", readonly=True, index=True)
    subscription_ref = fields.Char(string="Subscription ID", readonly=True, index=True)

    entity_legal_name = fields.Char(string="Legal Name", readonly=True, tracking=True)
    entity_trn = fields.Char(string="TRN", readonly=True, index=True)
    entity_peppol_id = fields.Char(string="Peppol ID", readonly=True, index=True)
    entity_trade_licence = fields.Char(string="Trade Licence", readonly=True)
    entity_nature_of_business = fields.Char(string="Nature of Business", readonly=True)
    entity_address = fields.Text(string="Address", readonly=True)
    contact_name = fields.Char(string="Contact", readonly=True)
    contact_designation = fields.Char(string="Designation", readonly=True)
    contact_email = fields.Char(string="Contact Email", readonly=True)
    contact_phone = fields.Char(string="Contact Phone", readonly=True)
    emaratax_email = fields.Char(string="EmaraTax Email", readonly=True)
    plan = fields.Char(readonly=True)

    product_id = fields.Many2one("einv.v2.product", string="Service", readonly=True, ondelete="restrict")
    service_code = fields.Char(string="Service Code", readonly=True)
    service_name = fields.Char(string="Service Name", readonly=True)
    service_quantity = fields.Float(string="Quantity", readonly=True, default=1.0)
    service_unit_price = fields.Float(string="Unit Price", readonly=True, digits="Product Price")
    service_tax_rate = fields.Float(string="VAT %", readonly=True)
    currency_id = fields.Many2one("res.currency", readonly=True,
                                  default=lambda self: self.env.company.currency_id)
    service_subtotal = fields.Monetary(string="Service Price", readonly=True)
    service_tax_amount = fields.Monetary(string="VAT", readonly=True)
    service_total = fields.Monetary(string="Service Total", readonly=True)

    received_at = fields.Datetime(string="First Received", default=fields.Datetime.now, readonly=True)
    last_synced_at = fields.Datetime(string="Last Update", readonly=True)
    cancelled_at = fields.Datetime(readonly=True)
    raw_payload = fields.Json(string="Last Payload", readonly=True, groups="einvoicing_v2_order_rk.group_admin")

    # ---------------------------------------------- delivery (consultants)
    stage_id = fields.Many2one("einv.v2.delivery.stage", string="Delivery Status", tracking=True, index=True,
                               ondelete="restrict", copy=False, group_expand="_read_group_stage_ids",
                               default=lambda self: self._default_stage())
    stage_is_done = fields.Boolean(related="stage_id.is_done", string="Delivered")
    consultant_id = fields.Many2one("res.users", string="Consultant", tracking=True, index=True,
                                    domain=[("share", "=", False)])
    start_date = fields.Date(tracking=True)
    target_date = fields.Date(string="Target Date", tracking=True)
    completed_date = fields.Date(tracking=True)
    delivery_notes = fields.Html(string="Delivery Notes")
    color = fields.Integer()

    _sql_constraints = [
        ("name_unique", "unique(name)", "A record with this reference already exists."),
    ]

    # ------------------------------------------------------------ stages
    @api.model
    def _stage_domain(self):
        return [("applies_to", "in", (self._stage_kind, "both"))]

    @api.model
    def _default_stage(self):
        return self.env["einv.v2.delivery.stage"].sudo().search(self._stage_domain(), limit=1)

    @api.model
    def _read_group_stage_ids(self, stages, domain):
        return stages.search(self._stage_domain())

    # --------------------------------------------------- write protection
    def write(self, vals):
        """Commercial fields belong to the middleware: only the API (which
        runs as superuser) may change them, so a consultant cannot edit a
        price or an entity by accident. Delivery fields are free to edit."""
        if not self.env.su:
            blocked = sorted(COMMERCIAL_FIELDS.intersection(vals))
            if blocked:
                raise UserError(_("These fields come from the eInvoicing platform and cannot be edited "
                                  "in Odoo: %s", ", ".join(self._fields[f].string for f in blocked)))
        if "stage_id" in vals and "completed_date" not in vals:
            stage = self.env["einv.v2.delivery.stage"].browse(vals["stage_id"])
            if stage.is_done:
                vals = dict(vals, completed_date=fields.Date.context_today(self))
        return super().write(vals)


class EinvV2GapAssessment(models.Model):
    _name = "einv.v2.gap.assessment"
    _description = "Einvoicing V2 Gap Assessment"
    _inherit = ["einv.v2.delivery.mixin"]
    _stage_kind = "gap"


class EinvV2Project(models.Model):
    _name = "einv.v2.project"
    _description = "Einvoicing V2 Connector Project"
    _inherit = ["einv.v2.delivery.mixin"]
    _stage_kind = "project"

    erp_system = fields.Selection(ERP_SYSTEMS, string="ERP System", required=True, readonly=True,
                                  tracking=True, index=True,
                                  help="Derived by the middleware from the connector product bought.")
    # Not asked during onboarding yet: the consultants fill these in. The API
    # only ever fills a blank one, it never overwrites what is typed here.
    erp_version = fields.Char(string="ERP Version", tracking=True)
    erp_hosting = fields.Char(string="Hosting", tracking=True, help="Cloud, on-premise, partner-hosted...")
    erp_contact_name = fields.Char(string="Technical Contact")
    erp_contact_email = fields.Char(string="Technical Contact Email")
    erp_contact_phone = fields.Char(string="Technical Contact Phone")

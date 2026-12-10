# -*- coding: utf-8 -*-
from odoo import _, api, fields, models

ORDER_STATUS = [
    ("draft", "Draft"),
    ("confirmed", "Confirmed"),
    ("completed", "Completed"),
    ("cancelled", "Cancelled"),
]
# What the order is for. One order per billing invoice, so a finance user can
# tell a renewal from a first purchase in the list without opening anything.
ORDER_KIND = [
    ("onboarding", "Onboarding"),
    ("renewal", "Renewal"),
    ("pack", "Add-on Pack"),
    ("upgrade", "Upgrade"),
    ("migration", "Migration"),
]
# Kinds that are a group's first V2 purchase. Only these open an AML Request:
# renewals, packs and upgrades sell more to a client the AML team has already
# reviewed.
AML_KINDS = ("onboarding", "migration")
INVOICE_STATUS = [
    ("not_invoiced", "Not Invoiced"),
    ("partial", "Partially Invoiced"),
    ("invoiced", "Fully Invoiced"),
]
PAYMENT_STATUS = [
    ("not_paid", "Not Paid"),
    ("partial", "Partially Paid"),
    ("paid", "Paid"),
]
EPS = 0.005


class EinvV2Order(models.Model):
    """A sale order received from the eInvoicing middleware, read-only.

    Its number is the middleware's own order number (no Odoo sequence). The
    API creates the order the first time and updates it after that. Odoo users
    can only read it.
    """
    _name = "einv.v2.order"
    _description = "Einvoicing V2 Order"
    _inherit = ["mail.thread"]
    _order = "order_date desc, id desc"

    name = fields.Char(string="Order Number", required=True, readonly=True, index=True, tracking=True)
    external_id = fields.Char(string="Middleware ID", readonly=True, index=True)
    order_date = fields.Date(readonly=True, tracking=True)
    status = fields.Selection(ORDER_STATUS, default="confirmed", readonly=True, tracking=True)
    kind = fields.Selection(ORDER_KIND, string="Kind", default="onboarding", required=True,
                            readonly=True, tracking=True, index=True)
    group_ref = fields.Char(string="Group ID", readonly=True, index=True)
    subscription_ref = fields.Char(string="Subscription ID", readonly=True, index=True)
    related_order_ref = fields.Char(string="Related Order No.", readonly=True,
                                    help="The order this one follows on from, as the middleware named it "
                                         "(e.g. the group's onboarding order for a renewal).")
    related_order_id = fields.Many2one("einv.v2.order", string="Related Order", readonly=True, index=True,
                                       ondelete="set null")
    follow_on_order_ids = fields.One2many("einv.v2.order", "related_order_id", string="Follow-on Orders",
                                          readonly=True)
    period_start = fields.Date(string="Period Start", readonly=True)
    period_end = fields.Date(string="Period End", readonly=True)
    upgrade_entity = fields.Char(string="Upgraded Entity", readonly=True)
    upgrade_from_plan = fields.Char(string="From Plan", readonly=True)
    upgrade_to_plan = fields.Char(string="To Plan", readonly=True)
    reference = fields.Char(readonly=True)
    notes = fields.Text(readonly=True)

    customer_name = fields.Char(readonly=True, tracking=True)
    customer_ref = fields.Char(string="Customer ID", readonly=True, index=True)
    customer_trn = fields.Char(string="Customer TRN", readonly=True)
    customer_peppol_id = fields.Char(string="Customer Peppol ID", readonly=True)
    customer_email = fields.Char(readonly=True)
    customer_phone = fields.Char(readonly=True)
    customer_address = fields.Text(readonly=True)
    partner_id = fields.Many2one("res.partner", string="Customer Contact", readonly=True, index=True,
                                 ondelete="set null", tracking=True,
                                 help="The Odoo contact linked when the AML request was accepted.")

    currency_id = fields.Many2one("res.currency", readonly=True,
                                  default=lambda self: self.env.company.currency_id)
    line_ids = fields.One2many("einv.v2.order.line", "order_id", string="Lines", readonly=True)
    amount_untaxed = fields.Monetary(compute="_compute_amounts", store=True, string="Untaxed")
    amount_tax = fields.Monetary(compute="_compute_amounts", store=True, string="Tax")
    amount_total = fields.Monetary(compute="_compute_amounts", store=True, string="Total", tracking=True)

    invoice_ids = fields.One2many("einv.v2.invoice", "order_id", string="Invoices", readonly=True)
    payment_ids = fields.One2many("einv.v2.payment", "order_id", string="Payments", readonly=True)
    invoice_count = fields.Integer(compute="_compute_billing", store=True)
    amount_invoiced = fields.Monetary(compute="_compute_billing", store=True, string="Invoiced")
    amount_paid = fields.Monetary(compute="_compute_billing", store=True, string="Paid")
    amount_due = fields.Monetary(compute="_compute_billing", store=True, string="Due")
    invoice_status = fields.Selection(INVOICE_STATUS, compute="_compute_billing", store=True,
                                      string="Invoice Status", tracking=True)
    payment_status = fields.Selection(PAYMENT_STATUS, compute="_compute_billing", store=True,
                                      string="Payment Status", tracking=True)

    gap_assessment_ids = fields.One2many("einv.v2.gap.assessment", "order_id", string="Gap Assessments",
                                         readonly=True)
    project_ids = fields.One2many("einv.v2.project", "order_id", string="Projects", readonly=True)
    gap_assessment_count = fields.Integer(compute="_compute_delivery_counts", string="Gap Assessments")
    project_count = fields.Integer(compute="_compute_delivery_counts", string="Projects")
    aml_review_id = fields.Many2one("einv.v2.aml.request", string="AML Request", readonly=True, copy=False)
    aml_review_state = fields.Selection(related="aml_review_id.state", string="AML Review", store=True)
    aml_case_state = fields.Selection(related="aml_review_id.aml_state", string="AML Case Status")
    received_at = fields.Datetime(string="First Received", default=fields.Datetime.now, readonly=True)
    last_synced_at = fields.Datetime(string="Last Update", readonly=True)
    raw_payload = fields.Json(string="Last Payload", readonly=True, groups="einvoicing_v2_order_rk.group_admin")

    _sql_constraints = [
        ("name_unique", "unique(name)", "An order with this number already exists."),
    ]

    @api.model_create_multi
    def create(self, vals_list):
        """A group's first V2 purchase (onboarding / migration) gets its AML
        Request (To Review). Renewals, packs and upgrades do not."""
        orders = super().create(vals_list)
        Review = self.env["einv.v2.aml.request"].sudo()
        for order in orders.filtered(lambda o: o.kind in AML_KINDS):
            order.sudo().aml_review_id = Review.create({"order_id": order.id})
        return orders

    @api.depends("gap_assessment_ids", "project_ids")
    def _compute_delivery_counts(self):
        for order in self:
            order.gap_assessment_count = len(order.gap_assessment_ids)
            order.project_count = len(order.project_ids)

    def action_open_gap_assessments(self):
        return self._open_delivery("einv.v2.gap.assessment", "Gap Assessments")

    def action_open_projects(self):
        return self._open_delivery("einv.v2.project", "Projects")

    def _open_delivery(self, model, title):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "name": title, "res_model": model,
                "view_mode": "list,form", "domain": [("order_id", "=", self.id)],
                "context": {"create": False}}

    # ------------------------------------------------------------ customer
    def _v2_matching_partner(self):
        """The existing customer, verified by email (case and spaces ignored).
        Only when the order carries no email does an exact TRN match count.
        A matched person is resolved to their company. Returns (partner, how)."""
        self.ensure_one()
        Partner = self.env["res.partner"].sudo()
        email = (self.customer_email or "").strip()
        if email:
            domain = [("email", "=ilike", email)]
        elif (self.customer_trn or "").strip():
            domain = [("vat", "=ilike", self.customer_trn.strip())]
        else:
            return Partner, False
        # Our own companies (and their staff, whose contacts roll up to them)
        # are never the customer: a test order placed with a KGRN address
        # must not invoice KGRN.
        own = self.env["res.company"].sudo().search([]).partner_id
        matches = Partner.search(domain, order="is_company desc, id asc").filtered(
            lambda p: p.commercial_partner_id not in own)
        if not matches:
            return Partner, False
        return matches[0].commercial_partner_id, "email" if email else "TRN"

    def _v2_create_partner(self, occasion):
        """A new company contact from the order's customer block. Created as
        superuser, like the AML portal does, so the contact policy's UI guards
        (create only from CRM / Services, mandatory address) do not apply.
        `occasion` says why, for the contact's notes."""
        self.ensure_one()
        lines = [l.strip() for l in (self.customer_address or "").splitlines() if l.strip()]
        company = self.env.company
        return self.env["res.partner"].sudo().create({
            "name": self.customer_name or self.customer_email or self.name,
            "is_company": True,
            "company_type": "company",
            "email": (self.customer_email or "").strip() or False,
            "phone": self.customer_phone or False,
            "vat": self.customer_trn or False,
            "street": lines[0] if lines else False,
            "street2": ", ".join(lines[1:]) or False,
            "country_id": company.country_id.id or False,
            "customer_rank": 1,
            "comment": _("Created from Einvoicing V2 order %(order)s %(occasion)s. Peppol ID: %(peppol)s",
                         order=self.name, occasion=occasion, peppol=self.customer_peppol_id or "-"),
        })

    def _v2_get_partner(self, occasion):
        """The order's customer contact: the one already linked, else the
        verified existing contact, else a new one. Links it to the order."""
        self.ensure_one()
        own = self.env["res.company"].sudo().search([]).partner_id
        if self.partner_id and self.partner_id.commercial_partner_id not in own:
            return self.partner_id.commercial_partner_id
        partner, matched_by = self._v2_matching_partner()
        how = _("existing customer matched by %s") % matched_by if partner else _("new customer created")
        partner = partner or self._v2_create_partner(occasion)
        self.sudo().partner_id = partner
        self.sudo().message_post(body=_("Customer contact linked %(occasion)s: %(partner)s (%(how)s).",
                                        occasion=occasion, partner=partner.display_name, how=how))
        return partner

    @api.depends("line_ids.subtotal", "line_ids.tax_amount", "line_ids.total")
    def _compute_amounts(self):
        for order in self:
            order.amount_untaxed = sum(order.line_ids.mapped("subtotal"))
            order.amount_tax = sum(order.line_ids.mapped("tax_amount"))
            order.amount_total = sum(order.line_ids.mapped("total"))

    @api.depends("amount_total", "invoice_ids.status", "invoice_ids.amount_total",
                 "invoice_ids.amount_paid")
    def _compute_billing(self):
        for order in self:
            live = order.invoice_ids.filtered(lambda inv: inv.status != "cancelled")
            invoiced = sum(live.mapped("amount_total"))
            paid = sum(live.mapped("amount_paid"))
            order.invoice_count = len(live)
            order.amount_invoiced = invoiced
            order.amount_paid = paid
            order.amount_due = max(invoiced - paid, 0.0)
            if not live:
                order.invoice_status = "not_invoiced"
            elif order.amount_total > EPS and invoiced < order.amount_total - EPS:
                order.invoice_status = "partial"
            else:
                order.invoice_status = "invoiced"
            if paid <= EPS:
                order.payment_status = "not_paid"
            elif invoiced > EPS and paid >= invoiced - EPS:
                order.payment_status = "paid"
            else:
                order.payment_status = "partial"


class EinvV2OrderLine(models.Model):
    _name = "einv.v2.order.line"
    _description = "Einvoicing V2 Order Line"
    _order = "order_id, sequence, id"

    order_id = fields.Many2one("einv.v2.order", required=True, ondelete="cascade", index=True, readonly=True)
    sequence = fields.Integer(default=10, readonly=True)
    product_id = fields.Many2one("einv.v2.product", ondelete="restrict", index=True, readonly=True)
    product_code = fields.Char(related="product_id.code", string="Code")
    description = fields.Text(readonly=True)
    quantity = fields.Float(digits="Product Unit of Measure", default=1.0, readonly=True)
    uom = fields.Char(string="Unit", readonly=True)
    unit_price = fields.Float(digits="Product Price", readonly=True)
    discount = fields.Float(string="Discount %", readonly=True)
    tax_rate = fields.Float(string="Tax %", readonly=True)
    currency_id = fields.Many2one(related="order_id.currency_id")
    subtotal = fields.Monetary(readonly=True)
    tax_amount = fields.Monetary(string="Tax", readonly=True)
    total = fields.Monetary(readonly=True)

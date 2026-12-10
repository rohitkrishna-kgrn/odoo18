# -*- coding: utf-8 -*-
"""AML Requests for V2 orders.

Every new V2 order gets one AML Request (state "To Review"). The AML team, or
a V2 Administrator, either:

* **Accepts** it: a case is opened in the existing AML module
  (aml_automation_extended_rk) in its "New Request" state, exactly as if the
  client had submitted the KYC web form. It gets the next AML reference from
  that module's sequence, a 24-hour deadline, the entity document checklist,
  and the module's usual notification to AML Managers. The AML team then works
  it there (Accept, In Progress, ...).
* **Bypasses** it, with a reason (as the AML module's own bypass asks): no AML
  case is opened.
"""
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

REVIEW_STATE = [
    ("pending", "To Review"),
    ("accepted", "Accepted"),
    ("bypassed", "Bypassed"),
]

# The entity document checklist the AML module creates for an entity KYC
# (aml_automation_extended_rk, sale.order._create_aml_request_and_send_form).
ENTITY_DOCS = [
    ("trade_license", 10), ("branch_licenses", 20), ("cert_incorporation", 30),
    ("vat_corp_tax", 40), ("moa", 50), ("cert_incumbency", 60), ("board_resolution", 70),
    ("share_certificates", 80), ("org_chart", 90), ("lease_agreement", 100),
    ("business_profile", 110), ("authorized_signatories", 120), ("family_book", 130),
    ("residing_together_declaration", 140), ("related_party_licenses", 150),
]


class EinvV2AmlRequest(models.Model):
    _name = "einv.v2.aml.request"
    _description = "Einvoicing V2 AML Request"
    _inherit = ["mail.thread"]
    _order = "id desc"

    name = fields.Char(string="Reference", required=True, readonly=True, copy=False, default="New")
    order_id = fields.Many2one("einv.v2.order", required=True, readonly=True, ondelete="cascade", index=True)
    customer_name = fields.Char(related="order_id.customer_name", store=True)
    customer_trn = fields.Char(related="order_id.customer_trn")
    customer_email = fields.Char(related="order_id.customer_email")
    order_date = fields.Date(related="order_id.order_date", store=True)
    currency_id = fields.Many2one(related="order_id.currency_id")
    amount_total = fields.Monetary(related="order_id.amount_total", string="Order Total")
    state = fields.Selection(REVIEW_STATE, default="pending", readonly=True, tracking=True, index=True)
    aml_request_id = fields.Many2one("aml.request", string="AML Case", readonly=True, copy=False, tracking=True)
    partner_id = fields.Many2one(related="aml_request_id.partner_id", string="Customer")
    aml_reference = fields.Char(related="aml_request_id.name", string="AML Reference")
    aml_state = fields.Selection(related="aml_request_id.state", string="AML Status")
    bypass_reason = fields.Text(readonly=True, tracking=True)
    decided_by = fields.Many2one("res.users", readonly=True)
    decided_on = fields.Datetime(readonly=True)
    can_decide = fields.Boolean(compute="_compute_can_decide")

    _sql_constraints = [
        ("order_unique", "unique(order_id)", "This order already has an AML request."),
    ]

    @api.model_create_multi
    def create(self, vals_list):
        sequence = self.env["ir.sequence"].sudo()
        for vals in vals_list:
            if vals.get("name", "New") == "New":
                vals["name"] = sequence.next_by_code("einv.v2.aml.request") or "New"
        return super().create(vals_list)

    # ------------------------------------------------------------ rights
    @api.model
    def _user_can_decide(self):
        user = self.env.user
        return (user.has_group("aml_automation_extended_rk.group_aml_user")
                or user.has_group("einvoicing_v2_order_rk.group_admin"))

    def _compute_can_decide(self):
        allowed = self._user_can_decide()
        for rec in self:
            rec.can_decide = allowed and rec.state == "pending"

    def _check_can_decide(self):
        if not self._user_can_decide():
            raise UserError(_("Only the AML team or an Einvoicing V2 Administrator can accept or bypass AML requests."))
        for rec in self:
            if rec.state != "pending":
                raise UserError(_("%s has already been decided (%s).") % (rec.name, dict(REVIEW_STATE)[rec.state]))

    # ----------------------------------------------------------- accept
    def _matching_partner(self):
        """The existing customer, verified by email (case and spaces ignored).
        Only when the order carries no email does an exact TRN match count.
        A matched person is resolved to their company."""
        order = self.order_id
        Partner = self.env["res.partner"].sudo()
        email = (order.customer_email or "").strip()
        if email:
            domain = [("email", "=ilike", email)]
        elif (order.customer_trn or "").strip():
            domain = [("vat", "=ilike", order.customer_trn.strip())]
        else:
            return Partner, False
        matches = Partner.search(domain, order="is_company desc, id asc")
        if not matches:
            return Partner, False
        return matches[0].commercial_partner_id, "email" if email else "TRN"

    def _create_partner(self):
        """A new company contact from the V2 order's customer block. Created as
        superuser, like the AML portal does, so the contact policy's UI guards
        (create only from CRM / Services, mandatory address) do not apply."""
        order = self.order_id
        lines = [l.strip() for l in (order.customer_address or "").splitlines() if l.strip()]
        company = self.env.company
        return self.env["res.partner"].sudo().create({
            "name": order.customer_name or order.customer_email or order.name,
            "is_company": True,
            "company_type": "company",
            "email": (order.customer_email or "").strip() or False,
            "phone": order.customer_phone or False,
            "vat": order.customer_trn or False,
            "street": lines[0] if lines else False,
            "street2": ", ".join(lines[1:]) or False,
            "country_id": company.country_id.id or False,
            "customer_rank": 1,
            "comment": _("Created from Einvoicing V2 order %(order)s on AML acceptance (AML Request %(ref)s). "
                         "Peppol ID: %(peppol)s", order=order.name, ref=self.name,
                         peppol=order.customer_peppol_id or "-"),
        })

    def _resolve_partner(self):
        """Return (partner, how): the verified existing customer, or a new one."""
        partner, matched_by = self._matching_partner()
        if partner:
            return partner, _("existing customer matched by %s") % matched_by
        return self._create_partner(), _("new customer created")

    def action_accept(self):
        self._check_can_decide()
        AmlRequest = self.env["aml.request"].sudo()
        for rec in self:
            order = rec.order_id
            partner, how = rec._resolve_partner()
            if not order.partner_id:
                order.sudo().partner_id = partner
            now = fields.Datetime.now()
            # The same values the AML module writes when a KYC form arrives
            # (controllers/main.py submit_form): sequence reference, New
            # Request, 24-hour deadline.
            aml = AmlRequest.create({
                "name": self.env["ir.sequence"].sudo().next_by_code("aml.request") or "New",
                "state": "new",
                "deadline": now + timedelta(hours=24),
                "kyc_type": "entity",
                "company_id": self.env.company.id,
                "partner_id": partner.id,
                "einv_v2_order_id": order.id,
                "ent_entity_name": order.customer_name or False,
                "ent_contact_email": order.customer_email or False,
                "ent_contact_mobile": order.customer_phone or False,
                "ent_registered_address": order.customer_address or False,
            })
            for doc_key, seq in ENTITY_DOCS:
                self.env["aml.request.document"].sudo().create(
                    {"request_id": aml.id, "doc_key": doc_key, "sequence": seq})
            aml.message_post(body=_(
                "Opened from Einvoicing V2 order %(order)s (AML Request %(ref)s), accepted by %(user)s.",
                order=order.name, ref=rec.name, user=self.env.user.name))
            rec.sudo().write({"state": "accepted", "aml_request_id": aml.id,
                              "decided_by": self.env.user.id, "decided_on": now})
            rec.sudo().message_post(body=_(
                "Accepted. AML case %(aml)s opened in the AML module as a New Request. Client: %(partner)s (%(how)s).",
                aml=aml.name, partner=partner.display_name, how=how))
            partner.message_post(body=_("Linked to AML case %(aml)s from Einvoicing V2 order %(order)s (%(how)s).",
                                        aml=aml.name, order=order.name, how=how))
            try:
                aml._notify_aml_managers_v2(rec)
            except Exception:  # mail trouble must not undo the acceptance
                pass
        return True

    # ----------------------------------------------------------- bypass
    def action_open_bypass(self):
        self.ensure_one()
        self._check_can_decide()
        return {
            "type": "ir.actions.act_window",
            "name": _("Bypass AML Request"),
            "res_model": "einv.v2.aml.bypass.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_request_id": self.id},
        }

    def _bypass(self, reason):
        self._check_can_decide()
        if not (reason or "").strip():
            raise UserError(_("Give a reason for bypassing the AML check."))
        for rec in self:
            rec.sudo().write({"state": "bypassed", "bypass_reason": reason.strip(),
                              "decided_by": self.env.user.id, "decided_on": fields.Datetime.now()})
            rec.sudo().message_post(body=_("Bypassed by %(user)s. Reason: %(reason)s",
                                           user=self.env.user.name, reason=reason.strip()))

    def action_open_aml_case(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "res_model": "aml.request",
            "res_id": self.aml_request_id.id,
            "views": [[False, "form"]],
            "target": "current",
        }


class EinvV2AmlBypassWizard(models.TransientModel):
    _name = "einv.v2.aml.bypass.wizard"
    _description = "Bypass a V2 AML Request"

    request_id = fields.Many2one("einv.v2.aml.request", required=True)
    reason = fields.Text(required=True)

    def action_confirm(self):
        self.ensure_one()
        self.request_id._bypass(self.reason)
        return {"type": "ir.actions.act_window_close"}


class AmlRequest(models.Model):
    """The existing AML case, linked back to the V2 order it came from."""
    _inherit = "aml.request"

    einv_v2_order_id = fields.Many2one("einv.v2.order", string="Einvoicing V2 Order", readonly=True,
                                       index=True, tracking=True)

    def _notify_aml_managers_v2(self, review):
        """The AML module's new-request email to AML Managers (same recipients,
        branded shell and sender), worded for a V2 order instead of a web form."""
        self.ensure_one()
        manager_group = self.env.ref("aml_automation_extended_rk.group_aml_manager")
        managers = self.env["res.users"].sudo().search([("groups_id", "in", [manager_group.id]),
                                                         ("active", "=", True)])
        subject = _("New AML Request: %s") % self.name
        body = self._email_shell(title=subject, body_html=self._build_notification_body(
            intro=_("A new AML request <strong>%s</strong> was opened from an Einvoicing V2 order.") % self.name,
            kv_rows=[
                (_("Client"), self.partner_id.name or self.ent_entity_name or "-"),
                (_("V2 Order"), review.order_id.name),
                (_("KYC Type"), dict(self._fields["kyc_type"].selection).get(self.kyc_type or "", "")),
                (_("Deadline"), self.deadline),
            ]))
        email_from = self._get_mail_from()
        for manager in managers.filtered("email"):
            self.env["mail.mail"].sudo().create({
                "subject": subject, "body_html": body, "email_from": email_from,
                "email_to": manager.email, "author_id": self.env.user.partner_id.id,
            }).send()

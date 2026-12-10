# -*- coding: utf-8 -*-
"""Configuration > Notifications: who hears about new gap assessments and
connector projects arriving from the eInvoicing platform."""
import logging

from markupsafe import Markup, escape

from odoo import _, api, fields, models

_logger = logging.getLogger(__name__)

NAVY = "#1f2a44"
ACCENT = "#F15C22"


class EinvV2NotifyConfig(models.Model):
    """A single settings record (xmlid notify_config_main)."""
    _name = "einv.v2.notify.config"
    _description = "Einvoicing V2 Notifications"

    name = fields.Char(default="Notifications", readonly=True)
    gap_user_ids = fields.Many2many(
        "res.users", "einv_v2_notify_gap_users_rel", "config_id", "user_id",
        string="Gap Assessment Recipients", domain=[("share", "=", False)],
        help="Notified when the platform sends a new gap assessment.")
    project_user_ids = fields.Many2many(
        "res.users", "einv_v2_notify_project_users_rel", "config_id", "user_id",
        string="Connector Project Recipients", domain=[("share", "=", False)],
        help="Notified when the platform sends a new connector project.")
    send_email = fields.Boolean(string="Send Email", default=True)
    send_inbox = fields.Boolean(string="Odoo Inbox Notification", default=True,
                                help="Also drop the notification in each recipient's Discuss inbox, "
                                     "so it is seen even when email is not delivered.")
    mail_server_ok = fields.Boolean(compute="_compute_mail_health")
    mail_health = fields.Char(compute="_compute_mail_health")

    @api.model
    def _get(self):
        config = self.env.ref("einvoicing_v2_order_rk.notify_config_main", raise_if_not_found=False)
        return (config or self.sudo().search([], limit=1)).sudo()

    @api.depends_context("uid")
    def _compute_mail_health(self):
        Mail = self.env["mail.mail"].sudo()
        since = fields.Datetime.subtract(fields.Datetime.now(), days=3)
        failed = Mail.search_count([("state", "=", "exception"), ("create_date", ">=", since)])
        sent = Mail.search_count([("state", "=", "sent"), ("create_date", ">=", since)])
        for rec in self:
            rec.mail_server_ok = not failed or bool(sent)
            rec.mail_health = (_("%(failed)s emails failed and %(sent)s were sent in the last 3 days. "
                                 "Check Settings > Technical > Outgoing Mail Servers.",
                                 failed=failed, sent=sent) if failed and not sent else False)

    def action_save(self):
        return {"type": "ir.actions.client", "tag": "display_notification",
                "params": {"type": "success", "message": _("Notification settings saved.")}}

    # ------------------------------------------------------------ sending
    @api.model
    def _notify_new_delivery(self, record, kind):
        """Tell the configured users about a record the API just created.
        Never raises: a mail problem must not fail the middleware's call."""
        try:
            config = self._get()
            if not config:
                return
            users = (config.gap_user_ids if kind == "gap" else config.project_user_ids).filtered("active")
            if not users or not (config.send_email or config.send_inbox):
                return
            label = _("Gap Assessment") if kind == "gap" else _("Connector Project")
            subject = _("New %(label)s: %(entity)s (%(ref)s)", label=label,
                        entity=record.entity_legal_name, ref=record.name)
            rows = [
                (_("Reference"), record.name),
                (_("Entity"), record.entity_legal_name),
                (_("TRN"), record.entity_trn),
                (_("Peppol ID"), record.entity_peppol_id),
                (_("Plan"), record.plan),
            ]
            if kind == "project":
                rows.append((_("ERP System"), dict(record._fields["erp_system"].selection).get(record.erp_system)))
            rows += [
                (_("Service"), record.service_name),
                (_("Service Price"), "%s %s (VAT %s)" % (record.currency_id.name or "", "{:,.2f}".format(
                    record.service_subtotal), "{:,.2f}".format(record.service_tax_amount))),
                (_("Order / Invoice"), "%s / %s" % (record.order_number or "-", record.invoice_number or "-")),
                (_("Contact"), " - ".join(filter(None, [record.contact_name, record.contact_designation,
                                                        record.contact_email]))),
            ]
            url = "%s/odoo/action-einvoicing_v2_order_rk.action_v2_%ss/%s" % (
                record.get_base_url(), "gap_assessment" if kind == "gap" else "project", record.id)
            if config.send_email:
                self._send_email(users, subject, label, rows, url)
            if config.send_inbox:
                inbox_partners = users.filtered(lambda u: u.notification_type == "inbox").partner_id
                if inbox_partners:
                    record.message_notify(
                        partner_ids=inbox_partners.ids, subject=subject,
                        body=Markup("<p>%s</p>") % _("A new %(label)s arrived from the eInvoicing platform: "
                                                     "%(entity)s (%(ref)s).", label=label,
                                                     entity=record.entity_legal_name, ref=record.name),
                        subtype_xmlid="mail.mt_note", email_layout_xmlid="mail.mail_notification_light")
            record.message_post(
                body=Markup("<p>%s</p>") % _("New-record notification sent to: %s",
                                             ", ".join(users.mapped("name"))),
                subtype_xmlid="mail.mt_note")
        except Exception:
            _logger.exception("Einvoicing V2: could not send the new %s notification for %s", kind, record.name)

    @api.model
    def _send_email(self, users, subject, label, rows, url):
        company = self.env.company
        params = self.env["ir.config_parameter"].sudo()
        alias, domain = params.get_param("mail.default.from"), params.get_param("mail.catchall.domain")
        email_from = ("%s@%s" % (alias, domain)) if alias and domain else (company.email or "")
        table = Markup("").join(
            Markup('<tr><td style="padding:7px 10px;color:#666666;width:38%%;border-bottom:1px solid #eeeeee;">%s</td>'
                   '<td style="padding:7px 10px;color:%s;border-bottom:1px solid #eeeeee;"><strong>%s</strong></td></tr>')
            % (k, NAVY, v) for k, v in rows if v)
        body = Markup("""
<table role="presentation" width="100%%" cellpadding="0" cellspacing="0" style="background:#eef1f8;padding:24px 0;font-family:Arial,Helvetica,sans-serif;">
<tr><td align="center">
<table role="presentation" width="640" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:8px;border:1px solid #dde2ee;">
  <tr><td style="padding:20px 28px 14px;border-bottom:3px solid %(accent)s;">
    <div style="color:%(navy)s;font-size:18px;font-weight:700;">%(title)s</div>
    <div style="color:#888888;font-size:12px;margin-top:3px;">%(company)s - Einvoicing V2</div>
  </td></tr>
  <tr><td style="padding:22px 28px;">
    <p style="color:%(navy)s;font-size:14px;line-height:1.6;margin:0 0 16px;">%(intro)s</p>
    <table role="presentation" width="100%%" cellpadding="0" cellspacing="0" style="font-size:13px;border-collapse:collapse;">%(table)s</table>
    <p style="margin:22px 0 0;"><a href="%(url)s" style="background:%(navy)s;color:#ffffff;text-decoration:none;padding:10px 18px;border-radius:5px;font-size:13px;font-weight:700;">%(button)s</a></p>
  </td></tr>
  <tr><td style="padding:14px 28px;border-top:1px solid #eeeeee;color:#999999;font-size:11px;">%(footer)s</td></tr>
</table></td></tr></table>""") % {
            "accent": ACCENT, "navy": NAVY, "title": escape(subject), "company": escape(company.name),
            "intro": _("A new %s has arrived from the eInvoicing platform and is ready to be assigned.") % label,
            "table": table, "url": url, "button": _("Open in Odoo"),
            "footer": _("You receive this because you are set as a recipient under Einvoicing V2 Order > "
                        "Configuration > Notifications."),
        }
        Mail = self.env["mail.mail"].sudo()
        for user in users.filtered("email"):
            Mail.create({"subject": subject, "email_from": email_from, "email_to": user.email_formatted,
                         "body_html": body, "auto_delete": True})

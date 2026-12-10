# -*- coding: utf-8 -*-
"""Posting V2 invoices and payments into Accounting.

Every V2 invoice becomes a posted customer invoice (account.move) in the
eInvoicing V2 sales journal, numbered with the platform's own invoice number.
Every V2 payment becomes a posted customer payment (account.payment) in the
bank journal chosen for its method, reconciled against that invoice. A
reversal becomes a customer refund, matched against the payment it undoes.

The platform stays the source of truth: the API stores what it is sent first,
then the sync runs in its own savepoint. If Accounting refuses (no journal for
a method, a tax rate nobody mapped, a rule in another module), the V2 record
keeps an error or a waiting note, nothing half-made is left behind, and the
10-minute cron or Sync Now tries again.
"""
import hashlib
import json
import logging
from collections import Counter

from markupsafe import Markup

from odoo import Command, SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import UserError

from .order import EPS

_logger = logging.getLogger(__name__)

ACCOUNTING_STATE = [
    ("pending", "Waiting"),
    ("synced", "In Accounting"),
    ("error", "Error"),
    ("skipped", "Not Posted"),
]
JOURNAL_CODE = "KXV2"


def _normalise_method(value):
    return "_".join(str(value or "").strip().lower().replace("-", " ").split())


class EinvV2AccountingConfig(models.Model):
    """Configuration > Accounting: a single settings record (xmlid
    accounting_config_main)."""
    _name = "einv.v2.accounting.config"
    _description = "Einvoicing V2 Accounting Settings"

    name = fields.Char(default="Accounting", readonly=True)
    sync_enabled = fields.Boolean(
        string="Post to Accounting", default=True,
        help="When off, invoices and payments are still received but wait here; "
             "turning it back on posts everything that waited.")
    journal_id = fields.Many2one(
        "account.journal", string="Invoice Journal", domain=[("type", "=", "sale")],
        help="Customer invoices are posted here, numbered with the platform's invoice number.")
    company_id = fields.Many2one(related="journal_id.company_id", string="Company")
    currency_id = fields.Many2one(related="journal_id.company_id.currency_id")
    income_account_id = fields.Many2one(related="journal_id.default_account_id", string="Income Account",
                                        readonly=False)
    ar_responsible_ids = fields.Many2many(
        "res.users", "einv_v2_accounting_ar_users_rel", "config_id", "user_id",
        string="AR Responsible", domain=[("share", "=", False)],
        help="Set on every posted invoice. Accounting requires at least one AR Responsible "
             "on customer invoices.")
    tax_map_ids = fields.One2many("einv.v2.accounting.tax", "config_id", string="Tax Mapping")
    payment_journal_ids = fields.One2many("einv.v2.payment.journal", "config_id", string="Payment Journals")
    default_payment_journal_id = fields.Many2one(
        "account.journal", string="Default Payment Journal", domain=[("type", "in", ("bank", "cash"))],
        help="Used for any payment method that has no journal of its own in the list.")

    invoice_pending_count = fields.Integer(compute="_compute_counts")
    invoice_error_count = fields.Integer(compute="_compute_counts")
    payment_pending_count = fields.Integer(compute="_compute_counts")
    payment_error_count = fields.Integer(compute="_compute_counts")
    invoice_synced_count = fields.Integer(compute="_compute_counts")
    payment_synced_count = fields.Integer(compute="_compute_counts")

    @api.model
    def _get(self):
        config = self.env.ref("einvoicing_v2_order_rk.accounting_config_main", raise_if_not_found=False)
        return (config or self.sudo().search([], limit=1)).sudo()

    def _compute_counts(self):
        Invoice = self.env["einv.v2.invoice"].sudo()
        Payment = self.env["einv.v2.payment"].sudo()
        inv = Counter(dict(Invoice._read_group([], ["accounting_state"], ["__count"])))
        pay = Counter(dict(Payment._read_group([], ["accounting_state"], ["__count"])))
        for rec in self:
            rec.invoice_pending_count = inv["pending"]
            rec.invoice_error_count = inv["error"]
            rec.invoice_synced_count = inv["synced"]
            rec.payment_pending_count = pay["pending"]
            rec.payment_error_count = pay["error"]
            rec.payment_synced_count = pay["synced"]

    @api.constrains("journal_id", "default_payment_journal_id")
    def _check_journal_companies(self):
        for rec in self:
            pay = rec.default_payment_journal_id
            if pay and rec.journal_id and pay.company_id != rec.journal_id.company_id:
                raise UserError(_("The default payment journal must belong to %s.") % rec.journal_id.company_id.name)

    # ------------------------------------------------------------ defaults
    @api.model
    def _setup_defaults(self):
        """Create the V2 journal and fill empty settings. Safe to run again."""
        config = self._get()
        if not config:
            return
        vals = {}
        company = config.journal_id.company_id or self.env.ref("base.main_company")
        if not config.journal_id:
            Journal = self.env["account.journal"].sudo()
            journal = Journal.search([("code", "=", JOURNAL_CODE), ("company_id", "=", company.id)], limit=1)
            if not journal:
                sales = Journal.search([("type", "=", "sale"), ("company_id", "=", company.id)],
                                       order="sequence, id", limit=1)
                journal = Journal.create({
                    "name": "eInvoicing V2 Invoices",
                    "code": JOURNAL_CODE,
                    "type": "sale",
                    "company_id": company.id,
                    "default_account_id": sales.default_account_id.id or False,
                })
            vals["journal_id"] = journal.id
        if not config.tax_map_ids:
            Tax = self.env["account.tax"].sudo()
            base = [("type_tax_use", "=", "sale"), ("amount_type", "=", "percent"),
                    ("company_id", "=", company.id)]
            five = company.account_sale_tax_id
            if not (five and five.amount == 5 and five.amount_type == "percent"):
                five = Tax.search(base + [("amount", "=", 5)], limit=1)
            zero = Tax.search(base + [("amount", "=", 0), ("name", "=", "0%")], limit=1) \
                or Tax.search(base + [("amount", "=", 0)], limit=1)
            vals["tax_map_ids"] = [Command.create({"rate": rate, "tax_id": tax.id})
                                   for rate, tax in ((5.0, five), (0.0, zero)) if tax]
        if not config.ar_responsible_ids:
            # Whoever owns most of the company's recent customer invoices.
            self.env.cr.execute("""
                SELECT r.user_id FROM account_move_ar_responsible_rel r
                  JOIN account_move m ON m.id = r.move_id
                  JOIN res_users u ON u.id = r.user_id AND u.active AND NOT u.share
                 WHERE m.company_id = %s AND m.move_type = 'out_invoice'
                   AND m.create_date > now() - interval '120 days'
                 GROUP BY r.user_id ORDER BY count(*) DESC LIMIT 1
            """, [company.id])
            row = self.env.cr.fetchone()
            if row:
                vals["ar_responsible_ids"] = [Command.set([row[0]])]
        if vals:
            config.write(vals)
        config._list_payment_methods()
        return config

    def _list_payment_methods(self):
        """Every method the platform has used gets a row, so it can be given a journal."""
        self.ensure_one()
        self.env.cr.execute("SELECT DISTINCT method FROM einv_v2_payment WHERE method IS NOT NULL")
        known = set(self.payment_journal_ids.mapped("method"))
        new = {_normalise_method(m) for (m,) in self.env.cr.fetchall()} - known - {""}
        if new:
            self.write({"payment_journal_ids": [Command.create({"method": m}) for m in sorted(new)]})

    # ------------------------------------------------------------ lookups
    def _tax_for_rate(self, rate):
        self.ensure_one()
        line = self.tax_map_ids.filtered(lambda l: abs(l.rate - (rate or 0.0)) < 0.001)[:1]
        if not line.tax_id:
            raise UserError(_("No Accounting tax is mapped for %s%% VAT. Add it under "
                              "Einvoicing V2 Order > Configuration > Accounting > Tax Mapping.") % (rate or 0))
        return line.tax_id

    def _payment_journal(self, method):
        """(journal, note): the journal for this method, or why there is none."""
        self.ensure_one()
        key = _normalise_method(method)
        row = self.payment_journal_ids.filtered(lambda l: l.method == key)[:1]
        if not row and key:
            # A method seen for the first time is listed straight away.
            row = self.env["einv.v2.payment.journal"].sudo().create({"config_id": self.id, "method": key})
        journal = row.journal_id or self.default_payment_journal_id
        if journal:
            return journal, False
        return False, _("Choose a payment journal for method '%s' under Einvoicing V2 Order > "
                        "Configuration > Accounting.") % (key or _("(none)"))

    def _accounting_env(self):
        """Accounting work runs as OdooBot (so documents show a real author,
        not the API's public user) inside the journal's company."""
        self.ensure_one()
        company = self.journal_id.company_id
        return self.env(user=SUPERUSER_ID, su=True,
                        context=dict(self.env.context, allowed_company_ids=company.ids))

    # ------------------------------------------------------------ actions
    def action_save(self):
        return {"type": "ir.actions.client", "tag": "display_notification",
                "params": {"type": "success", "message": _("Accounting settings saved.")}}

    def action_sync_now(self):
        self.ensure_one()
        if not self.sync_enabled:
            raise UserError(_("Turn on Post to Accounting first."))
        self.env["einv.v2.invoice"]._cron_sync_accounting(limit=None)
        self.invalidate_recordset()
        msg = _("%(inv)s invoices and %(pay)s payments are in Accounting. Waiting: %(ip)s invoices, "
                "%(pp)s payments. Errors: %(ie)s invoices, %(pe)s payments.",
                inv=self.invoice_synced_count, pay=self.payment_synced_count,
                ip=self.invoice_pending_count, pp=self.payment_pending_count,
                ie=self.invoice_error_count, pe=self.payment_error_count)
        kind = "warning" if (self.invoice_error_count or self.payment_error_count
                             or self.payment_pending_count or self.invoice_pending_count) else "success"
        return {"type": "ir.actions.client", "tag": "display_notification",
                "params": {"type": kind, "message": msg, "sticky": kind == "warning",
                           "next": {"type": "ir.actions.client", "tag": "soft_reload"}}}

    def _open(self, model, state, title):
        return {"type": "ir.actions.act_window", "name": title, "res_model": model,
                "view_mode": "list,form", "domain": [("accounting_state", "=", state)]}

    def action_open_invoice_errors(self):
        return self._open("einv.v2.invoice", "error", _("Invoices: Accounting errors"))

    def action_open_invoice_pending(self):
        return self._open("einv.v2.invoice", "pending", _("Invoices waiting for Accounting"))

    def action_open_payment_errors(self):
        return self._open("einv.v2.payment", "error", _("Payments: Accounting errors"))

    def action_open_payment_pending(self):
        return self._open("einv.v2.payment", "pending", _("Payments waiting for Accounting"))


class EinvV2AccountingTax(models.Model):
    _name = "einv.v2.accounting.tax"
    _description = "Einvoicing V2 Tax Mapping"
    _order = "rate desc"

    config_id = fields.Many2one("einv.v2.accounting.config", required=True, ondelete="cascade")
    rate = fields.Float(string="Platform VAT %", required=True)
    tax_id = fields.Many2one("account.tax", string="Accounting Tax", required=True,
                             domain=[("type_tax_use", "=", "sale")])

    _sql_constraints = [("rate_unique", "unique(config_id, rate)", "This VAT rate is already mapped.")]


class EinvV2PaymentJournal(models.Model):
    _name = "einv.v2.payment.journal"
    _description = "Einvoicing V2 Payment Journal"
    _order = "method"

    config_id = fields.Many2one("einv.v2.accounting.config", required=True, ondelete="cascade")
    method = fields.Char(string="Payment Method", required=True,
                         help="The method name the platform sends, e.g. stripe or bank_transfer.")
    journal_id = fields.Many2one("account.journal", string="Bank / Cash Journal",
                                 domain=[("type", "in", ("bank", "cash"))])
    payment_count = fields.Integer(compute="_compute_payment_count", string="Payments")

    _sql_constraints = [("method_unique", "unique(config_id, method)", "This payment method is already listed.")]

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals["method"] = _normalise_method(vals.get("method"))
        return super().create(vals_list)

    def write(self, vals):
        if "method" in vals:
            vals["method"] = _normalise_method(vals["method"])
        return super().write(vals)

    def _compute_payment_count(self):
        counts = Counter(_normalise_method(m) for m in
                         self.env["einv.v2.payment"].sudo().search([("method", "!=", False)]).mapped("method"))
        for row in self:
            row.payment_count = counts[row.method]


# =========================================================================
# V2 invoice -> customer invoice
# =========================================================================
class EinvV2Invoice(models.Model):
    _inherit = "einv.v2.invoice"

    account_move_id = fields.Many2one("account.move", string="Accounting Invoice", readonly=True, copy=False,
                                      index=True, ondelete="set null")
    account_credit_note_id = fields.Many2one("account.move", string="Accounting Credit Note", readonly=True,
                                             copy=False, ondelete="set null")
    accounting_state = fields.Selection(ACCOUNTING_STATE, string="Accounting", default="pending",
                                        readonly=True, index=True, copy=False)
    accounting_note = fields.Text(string="Accounting Note", readonly=True, copy=False)
    accounting_signature = fields.Char(readonly=True, copy=False)
    accounting_synced_at = fields.Datetime(string="Posted to Accounting", readonly=True, copy=False)
    accounting_payment_state = fields.Selection(related="account_move_id.payment_state",
                                                string="Accounting Payment Status")
    # Plain-text copies (related fields read as superuser) so V2 users who
    # have no Accounting rights can still see where the invoice went.
    account_move_name = fields.Char(related="account_move_id.name", string="Accounting Invoice")
    account_credit_note_name = fields.Char(related="account_credit_note_id.name", string="Credit Note")

    def action_open_account_move(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "res_model": "account.move", "view_mode": "form",
                "res_id": self.account_move_id.id}

    def action_sync_accounting(self):
        if not self.env.user.has_group("einvoicing_v2_order_rk.group_admin"):
            raise UserError(_("Only an Einvoicing V2 Administrator can retry the Accounting sync."))
        self.sudo()._v2_sync_accounting(force=True)
        return True

    # ------------------------------------------------------------ entry points
    @api.model
    def _cron_sync_accounting(self, limit=200):
        config = self.env["einv.v2.accounting.config"]._get()
        if not config or not config.sync_enabled:
            return True
        invoices = self.sudo().search([("accounting_state", "in", ("pending", "error"))], order="id", limit=limit)
        invoices._v2_sync_accounting()
        payments = self.env["einv.v2.payment"].sudo().search(
            [("accounting_state", "in", ("pending", "error")),
             ("invoice_id.accounting_state", "=", "synced")], order="id", limit=limit)
        payments._v2_sync_accounting()
        return True

    def _v2_sync_accounting(self, force=False):
        """Post each invoice (and then its payments) to Accounting. Never raises:
        a failure is written on the record and retried later."""
        config = self.env["einv.v2.accounting.config"]._get()
        if not config or not (config.sync_enabled or force):
            return
        for inv in self.sudo():
            try:
                with self.env.cr.savepoint():
                    inv._v2_sync_one(config)
            except Exception as exc:  # noqa: BLE001 - recorded, retried by the cron
                _logger.info("Einvoicing V2: invoice %s not posted to Accounting: %s", inv.name, exc)
                inv.write({"accounting_state": "error", "accounting_note": _error_text(exc)})
                continue
            if inv.accounting_state == "synced":
                inv.payment_ids.sorted(lambda p: (p.is_reversal, p.payment_date or fields.Date.today(), p.id)
                                       )._v2_sync_accounting(force=force)

    # ------------------------------------------------------------ the work
    def _v2_sync_one(self, config):
        self.ensure_one()
        if not config.journal_id:
            raise UserError(_("No invoice journal is set under Configuration > Accounting."))
        env = config._accounting_env()
        inv = self.with_env(env)
        move = inv.account_move_id

        if inv.status == "draft":
            if not move:
                inv.write({"accounting_state": "skipped",
                           "accounting_note": _("Still a draft on the platform. It is posted once issued.")})
                return
            raise UserError(_("The platform moved this invoice back to draft, but it is already posted "
                              "in Accounting as %s. Check it with the platform team.") % move.name)

        if inv.status == "cancelled":
            return inv._v2_cancel_in_accounting(config)

        if inv.account_credit_note_id:
            raise UserError(_("This invoice was cancelled in Accounting with credit note %s and the platform "
                              "now shows it issued again. Post a new invoice by hand if that is right.")
                            % inv.account_credit_note_id.name)

        partner = inv.order_id.with_env(env)._v2_get_partner(_("when its invoice was posted to Accounting"))
        values = inv._v2_move_values(config, partner)
        signature = _signature(values)
        if move and move.state == "posted" and signature == inv.accounting_signature:
            inv.write({"accounting_state": "synced", "accounting_note": False})
            return

        created = not move or move.state == "cancel"
        if created:
            move = env["account.move"].create(values)
        else:
            if move.state == "posted":
                move.button_draft()
            values["invoice_line_ids"] = [Command.clear()] + values["invoice_line_ids"]
            for key in ("name", "move_type", "journal_id", "company_id"):
                values.pop(key, None)
            move.write(values)
        if abs(move.amount_total - inv.amount_total) > 0.011:
            raise UserError(_("Accounting works the total out as %(odoo).2f but the platform invoice is "
                              "%(platform).2f. Check the tax mapping and the order lines.",
                              odoo=move.amount_total, platform=inv.amount_total))
        move.action_post()
        inv.write({
            "account_move_id": move.id,
            "accounting_state": "synced",
            "accounting_note": False,
            "accounting_signature": signature,
            "accounting_synced_at": fields.Datetime.now(),
        })
        if created:
            inv.message_post(body=Markup(_("Posted to Accounting as %s.")) % move._get_html_link())
            move.message_post(body=Markup(_("Posted from the eInvoicing V2 platform: invoice %(inv)s, "
                                            "order %(order)s.")) % {"inv": inv.name, "order": inv.order_id.name})
        else:
            inv.message_post(body=Markup(_("The platform changed this invoice; %s was reset, updated and "
                                           "posted again.")) % move._get_html_link())
            move.message_post(body=_("Updated from the eInvoicing V2 platform (invoice %s changed).") % inv.name)
            inv._v2_reconcile()

    def _v2_line_commands(self, config):
        """One accounting line per order line when the invoice bills the whole
        order (the normal case); otherwise one line for the invoice's amount."""
        self.ensure_one()
        order = self.order_id
        account = config.journal_id.default_account_id
        lines = []
        if order.line_ids and abs(order.amount_untaxed - self.amount_untaxed) <= EPS:
            for line in order.line_ids:
                qty, price, disc = line.quantity or 1.0, line.unit_price, line.discount or 0.0
                if abs(round(qty * price * (1 - disc / 100.0), 2) - line.subtotal) > EPS:
                    qty, price, disc = 1.0, line.subtotal, 0.0
                label = line.description or line.product_id.name or order.name
                if line.product_id.code and line.product_id.code not in label:
                    label = "[%s] %s" % (line.product_id.code, label)
                lines.append({"name": label, "quantity": qty, "price_unit": price, "discount": disc,
                              "account_id": account.id,
                              "tax_ids": [Command.set(config._tax_for_rate(line.tax_rate).ids)]})
        else:
            untaxed = self.amount_untaxed or (self.amount_total - self.amount_tax)
            rate = round(self.amount_tax / untaxed * 100.0, 2) if untaxed else 0.0
            lines.append({"name": _("Invoice %(inv)s for order %(order)s", inv=self.name, order=order.name),
                          "quantity": 1.0, "price_unit": untaxed, "account_id": account.id,
                          "tax_ids": [Command.set(config._tax_for_rate(rate).ids)]})
        return [Command.create(vals) for vals in lines]

    def _v2_move_values(self, config, partner):
        self.ensure_one()
        order = self.order_id
        if not config.ar_responsible_ids:
            raise UserError(_("Set an AR Responsible under Configuration > Accounting: Accounting requires "
                              "one on every customer invoice."))
        return {
            "move_type": "out_invoice",
            "journal_id": config.journal_id.id,
            "company_id": config.journal_id.company_id.id,
            "name": self.name,
            "partner_id": partner.id,
            "invoice_date": self.invoice_date or fields.Date.context_today(self),
            "invoice_date_due": self.due_date or self.invoice_date or fields.Date.context_today(self),
            "currency_id": self.currency_id.id or config.journal_id.company_id.currency_id.id,
            "ref": order.name,
            "invoice_origin": order.name,
            "payment_reference": self.name,
            "narration": self.notes or False,
            "ar_responsible_ids": [Command.set(config.ar_responsible_ids.ids)],
            "einv_v2_invoice_id": self.id,
            "einv_v2_source": _("Invoice %(inv)s, order %(order)s", inv=self.name, order=order.name),
            "invoice_line_ids": self._v2_line_commands(config),
        }

    def _v2_cancel_in_accounting(self, config):
        self.ensure_one()
        move = self.account_move_id
        if not move:
            self.write({"accounting_state": "skipped",
                        "accounting_note": _("Cancelled on the platform before it was posted.")})
            return
        if move.state == "draft":
            move.button_cancel()
            note = _("Cancelled on the platform; the draft in Accounting was cancelled.")
        elif move.state == "posted" and not self.account_credit_note_id:
            credit = move._reverse_moves([{
                "ref": _("Cancellation of %s") % self.name,
                "invoice_date": fields.Date.context_today(self),
                "ar_responsible_ids": [Command.set(config.ar_responsible_ids.ids)],
                "einv_v2_invoice_id": self.id,
                "einv_v2_source": _("Cancellation of invoice %(inv)s, order %(order)s",
                                    inv=self.name, order=self.order_id.name),
            }], cancel=True)
            self.account_credit_note_id = credit.id
            note = _("Cancelled on the platform; credit note %s posted in Accounting.") % credit.name
            self.message_post(body=Markup(_("Cancelled on the platform: credit note %s posted in Accounting."))
                              % credit._get_html_link())
        else:
            note = self.accounting_note
        self.write({"accounting_state": "synced", "accounting_note": note,
                    "accounting_synced_at": fields.Datetime.now()})

    def _v2_reconcile(self):
        """Match the invoice with its V2 payments from scratch: each reversal
        against the payment it undoes first, then whatever is left of the
        payments against the invoice."""
        self.ensure_one()
        move = self.account_move_id
        if not move or move.state != "posted":
            return
        receivable = move.line_ids.filtered(lambda l: l.account_id.account_type == "asset_receivable")
        pays = self.payment_ids.filtered(lambda p: p.account_payment_id.state not in (False, "draft", "canceled"))

        def recv_line(pay):
            return pay.account_payment_id.move_id.line_ids.filtered(
                lambda l: l.account_id in receivable.account_id)

        pay_lines = pays.account_payment_id.move_id.line_ids.filtered(
            lambda l: l.account_id in receivable.account_id)
        if not pay_lines:
            return
        pay_lines.remove_move_reconcile()
        for rev in pays.filtered("is_reversal"):
            if rev.reversal_of_id in pays:
                (recv_line(rev.reversal_of_id) | recv_line(rev)).reconcile()
        open_credits = pay_lines.filtered(lambda l: not l.reconciled and l.balance < 0)
        open_invoice = receivable.filtered(lambda l: not l.reconciled)
        if open_credits and open_invoice:
            (open_invoice | open_credits).reconcile()


# =========================================================================
# V2 payment -> customer payment
# =========================================================================
class EinvV2Payment(models.Model):
    _inherit = "einv.v2.payment"

    account_payment_id = fields.Many2one("account.payment", string="Accounting Payment", readonly=True,
                                         copy=False, index=True, ondelete="set null")
    accounting_state = fields.Selection(ACCOUNTING_STATE, string="Accounting", default="pending",
                                        readonly=True, index=True, copy=False)
    accounting_note = fields.Text(string="Accounting Note", readonly=True, copy=False)
    account_payment_name = fields.Char(related="account_payment_id.name", string="Accounting Payment")
    accounting_journal_name = fields.Char(related="account_payment_id.journal_id.name", string="Bank Journal")

    def action_open_account_payment(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "res_model": "account.payment", "view_mode": "form",
                "res_id": self.account_payment_id.id}

    def action_sync_accounting(self):
        if not self.env.user.has_group("einvoicing_v2_order_rk.group_admin"):
            raise UserError(_("Only an Einvoicing V2 Administrator can retry the Accounting sync."))
        invoices = self.sudo().invoice_id.filtered(lambda i: i.accounting_state != "synced")
        invoices._v2_sync_accounting(force=True)
        self.sudo()._v2_sync_accounting(force=True)
        return True

    def _v2_sync_accounting(self, force=False):
        config = self.env["einv.v2.accounting.config"]._get()
        if not config or not (config.sync_enabled or force):
            return
        # Originals before their reversals, so a reversal finds its payment.
        for pay in self.sudo().sorted(lambda p: (p.is_reversal, p.id)):
            if pay.accounting_state == "synced" and pay.account_payment_id:
                continue
            try:
                with self.env.cr.savepoint():
                    pay._v2_sync_one(config)
            except Exception as exc:  # noqa: BLE001
                _logger.info("Einvoicing V2: payment %s not posted to Accounting: %s", pay.reference, exc)
                pay.write({"accounting_state": "error", "accounting_note": _error_text(exc)})

    def _wait(self, note):
        self.write({"accounting_state": "pending", "accounting_note": note})

    def _v2_sync_one(self, config):
        self.ensure_one()
        env = config._accounting_env()
        pay = self.with_env(env)
        inv = pay.invoice_id
        move = inv.account_move_id
        if inv.accounting_state != "synced" or not move or move.state != "posted":
            return pay._wait(_("Waiting for invoice %s to be posted in Accounting.") % inv.name)
        original = pay.reversal_of_id
        if pay.is_reversal and original.accounting_state != "synced":
            return pay._wait(_("Waiting for the payment it reverses (%s) to be posted in Accounting.")
                             % (original.reference or original.id))
        journal, note = config._payment_journal(pay.method)
        if not journal:
            return pay._wait(note)
        if journal.company_id != move.company_id:
            raise UserError(_("Journal %(j)s belongs to %(c)s, not to %(m)s.", j=journal.display_name,
                              c=journal.company_id.name, m=move.company_id.name))
        memo = " - ".join(x for x in (pay.reference, inv.name, pay.method) if x)
        payment = env["account.payment"].create({
            "payment_type": "outbound" if pay.is_reversal else "inbound",
            "partner_type": "customer",
            "partner_id": move.commercial_partner_id.id,
            "amount": abs(pay.amount),
            "currency_id": inv.currency_id.id or move.currency_id.id,
            "date": pay.payment_date or fields.Date.context_today(pay),
            "journal_id": journal.id,
            "memo": memo,
            "payment_reference": pay.reference or False,
            "einv_v2_payment_id": pay.id,
            "einv_v2_source": (_("Refund %(ref)s reversing a payment on invoice %(inv)s") if pay.is_reversal
                               else _("Payment %(ref)s on invoice %(inv)s")) % {
                "ref": pay.reference or "-", "inv": inv.name},
        })
        payment.action_post()
        pay.write({"account_payment_id": payment.id, "accounting_state": "synced", "accounting_note": False})
        inv._v2_reconcile()
        what = _("Refund %s") if pay.is_reversal else _("Payment %s")
        inv.message_post(body=Markup(what % payment._get_html_link()) + Markup(" ") + _(
            "posted in Accounting (%(ref)s, %(amount).2f).", ref=pay.reference or "-", amount=pay.amount))


def _error_text(exc):
    text = getattr(exc, "args", [None])[0] if isinstance(exc, UserError) else None
    return str(text or exc)[:2000]


def _signature(values):
    """What the posted invoice was built from, to spot a platform change."""
    def clean(v):
        if isinstance(v, (list, tuple)):
            return [clean(x) for x in v]
        if isinstance(v, dict):
            return {k: clean(x) for k, x in sorted(v.items())}
        return v if isinstance(v, (int, float, str, bool, type(None))) else str(v)
    keep = {k: v for k, v in values.items() if k not in ("einv_v2_source", "narration")}
    return hashlib.sha1(json.dumps(clean(keep), sort_keys=True, default=str).encode()).hexdigest()


# =========================================================================
# Accounting side
# =========================================================================
class AccountMove(models.Model):
    _inherit = "account.move"

    einv_v2_invoice_id = fields.Many2one("einv.v2.invoice", string="Einvoicing V2 Invoice", readonly=True,
                                         copy=False, index="btree_not_null", ondelete="set null")
    einv_v2_source = fields.Char(string="Einvoicing V2 Source", readonly=True, copy=False)

    def _sequence_matches_date(self):
        # V2 invoices carry the platform's own number; never renumber them.
        if self.einv_v2_invoice_id and self.move_type == "out_invoice":
            return True
        return super()._sequence_matches_date()

    @api.constrains("sale_order_line_id", "service_engagement_id", "move_type", "company_id")
    def _check_sale_order_line_required(self):
        # V2 invoices come from the eInvoicing platform, not from an Odoo sale
        # order, so there is no Sale Order Line to link.
        return super(AccountMove, self.filtered(lambda m: not m.einv_v2_invoice_id)
                     )._check_sale_order_line_required()

    def _einv_push(self, push_state=None):
        # The platform issued these documents itself and already reports them
        # to the FTA: pushing them back would submit them twice.
        rest = self.filtered(lambda m: not m.einv_v2_invoice_id)
        if not rest:
            return {"succeeded": 0, "failed": 0, "submitted": 0}
        return super(AccountMove, rest)._einv_push(push_state=push_state)


class AccountPayment(models.Model):
    _inherit = "account.payment"

    einv_v2_payment_id = fields.Many2one("einv.v2.payment", string="Einvoicing V2 Payment", readonly=True,
                                         copy=False, index="btree_not_null", ondelete="set null")
    einv_v2_source = fields.Char(string="Einvoicing V2 Source", readonly=True, copy=False)

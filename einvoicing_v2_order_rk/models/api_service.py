# -*- coding: utf-8 -*-
"""The middleware API: every write to the V2 models goes through here.

The HTTP controllers only check the token, parse JSON and turn ApiError into
an HTTP status. Everything else is here, so it can be tested without HTTP.
All writes are sudo: Odoo users have read-only access to these models.
"""
import hmac
import secrets
from datetime import date, datetime

from odoo import api, fields, models

from .order import EPS, ORDER_KIND, ORDER_STATUS
from .invoice import INVOICE_STATE
from .product import normalise

TOKEN_PARAM = "einvoicing_v2_order.api_token"
MAX_LINES = 2000


class ApiError(Exception):
    """An error the caller can fix: carries the HTTP status to answer with."""

    def __init__(self, status, message, details=None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.details = details or {}


class EinvV2Api(models.AbstractModel):
    _name = "einv.v2.api"
    _description = "Einvoicing V2 Middleware API"

    # ------------------------------------------------------------------ token
    @api.model
    def _get_token(self):
        return self.env["ir.config_parameter"].sudo().get_param(TOKEN_PARAM) or ""

    @api.model
    def _ensure_token(self):
        if not self._get_token():
            self._set_new_token()

    @api.model
    def _set_new_token(self):
        token = secrets.token_urlsafe(32)
        self.env["ir.config_parameter"].sudo().set_param(TOKEN_PARAM, token)
        return token

    @api.model
    def _check_token(self, presented):
        expected = self._get_token()
        return bool(expected) and bool(presented) and hmac.compare_digest(
            str(presented).encode(), expected.encode())

    # ------------------------------------------------------------- parsing
    @staticmethod
    def _text(value):
        return str(value).strip() if value not in (None, False) else ""

    @staticmethod
    def _number(value, field, default=0.0):
        if value in (None, "", False):
            return default
        try:
            return float(value)
        except (TypeError, ValueError):
            raise ApiError(422, "'%s' must be a number" % field, {"field": field, "value": value})

    @staticmethod
    def _date(value, field):
        if value in (None, "", False):
            return False
        if isinstance(value, (date, datetime)):
            return value if isinstance(value, date) and not isinstance(value, datetime) else value.date()
        text = str(value).strip()
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
        except ValueError:
            raise ApiError(422, "'%s' must be a date like 2026-12-08" % field, {"field": field, "value": value})

    @staticmethod
    def _choice(value, field, choices, default):
        if value in (None, "", False):
            return default
        key = str(value).strip().lower()
        allowed = [c[0] for c in choices]
        if key not in allowed:
            raise ApiError(422, "'%s' must be one of: %s" % (field, ", ".join(allowed)),
                           {"field": field, "value": value})
        return key

    def _currency(self, code):
        if not code:
            return self.env.company.currency_id
        currency = self.env["res.currency"].sudo().with_context(active_test=False).search(
            [("name", "=", str(code).strip().upper())], limit=1)
        if not currency:
            raise ApiError(422, "Unknown currency '%s' - use an ISO code such as AED" % code,
                           {"field": "currency", "value": code})
        return currency

    @staticmethod
    def _require_dict(payload, what):
        if not isinstance(payload, dict):
            raise ApiError(400, "The %s must be a JSON object" % what)

    # ------------------------------------------------------------- products
    def _upsert_product(self, data, path="product"):
        """Find the product by code (or by name when there is no code); create
        it only when it is new. A repeat never overwrites what is stored, it
        only fills fields that were empty. Returns (product, created)."""
        self._require_dict(data, path)
        code = self._text(data.get("code") or data.get("sku"))
        name = self._text(data.get("name"))
        if not code and not name:
            raise ApiError(422, "%s needs a 'code' or a 'name'" % path, {"field": path})
        Product = self.env["einv.v2.product"].sudo().with_context(active_test=False)
        product = Product.search([("code_key", "=", normalise(code))], limit=1) if code else Product
        if not product:
            by_name = Product.search([("name_key", "=", normalise(name or code))], limit=1)
            # a product with no code yet can take this code; one with another code cannot
            if by_name and (not code or not by_name.code):
                product = by_name
        values = {
            "description": self._text(data.get("description")) or False,
            "uom": self._text(data.get("uom") or data.get("unit")) or False,
            "unit_price": self._number(data.get("unit_price", data.get("price")), path + ".unit_price"),
            "tax_rate": self._number(data.get("tax_rate"), path + ".tax_rate"),
        }
        if not product:
            product = Product.create(dict(values, name=name or code, code=code or False))
            return product, True
        updates = {"last_seen": fields.Datetime.now()}
        if code and not product.code:
            updates["code"] = code
        for key, value in values.items():
            if value and not product[key]:
                updates[key] = value
        product.write(updates)
        return product, False

    @api.model
    def api_upsert_products(self, payload):
        items = payload.get("products") if isinstance(payload, dict) and "products" in payload else payload
        if isinstance(items, dict):
            items = [items]
        if not isinstance(items, list) or not items:
            raise ApiError(400, "Send a product object, a list, or {\"products\": [...]}")
        results = []
        for index, item in enumerate(items):
            product, created = self._upsert_product(item, "products[%d]" % index)
            results.append(dict(self._product_dict(product), created=created))
        return {"products": results,
                "created": sum(1 for r in results if r["created"]),
                "reused": sum(1 for r in results if not r["created"])}

    # --------------------------------------------------------------- orders
    def _line_values(self, line, index, product):
        path = "lines[%d]" % index
        qty = self._number(line.get("quantity", line.get("qty")), path + ".quantity", 1.0)
        price = self._number(line.get("unit_price", line.get("price")), path + ".unit_price",
                             product.unit_price)
        discount = self._number(line.get("discount"), path + ".discount")
        tax_rate = self._number(line.get("tax_rate"), path + ".tax_rate", product.tax_rate)
        # Amounts the middleware sends win (they carry its own rounding);
        # missing ones are worked out here.
        subtotal = self._number(line.get("subtotal"), path + ".subtotal",
                                round(qty * price * (1 - discount / 100.0), 2))
        tax_amount = self._number(line.get("tax_amount"), path + ".tax_amount",
                                  round(subtotal * tax_rate / 100.0, 2))
        total = self._number(line.get("total"), path + ".total", round(subtotal + tax_amount, 2))
        return {
            "sequence": (index + 1) * 10,
            "product_id": product.id,
            "description": self._text(line.get("description")) or product.name,
            "quantity": qty,
            "uom": self._text(line.get("uom") or line.get("unit")) or product.uom or False,
            "unit_price": price,
            "discount": discount,
            "tax_rate": tax_rate,
            "subtotal": subtotal,
            "tax_amount": tax_amount,
            "total": total,
        }

    def _kind_values(self, payload, kind):
        """Subscription context shared by every kind, plus the upgrade block."""
        related_ref = self._text(payload.get("related_order_number")) or False
        related = self.env["einv.v2.order"].sudo().search([("name", "=", related_ref)], limit=1) \
            if related_ref else self.env["einv.v2.order"]
        values = {
            "kind": kind,
            "group_ref": self._text(payload.get("group_id")) or False,
            "subscription_ref": self._text(payload.get("subscription_id")) or False,
            "related_order_ref": related_ref,
            # linked when Odoo already holds it; the number is kept either way
            "related_order_id": related.id or False,
            "period_start": self._date(payload.get("period_start"), "period_start"),
            "period_end": self._date(payload.get("period_end"), "period_end"),
        }
        upgrade = payload.get("upgrade")
        if upgrade is not None:
            self._require_dict(upgrade, "'upgrade'")
            values.update({
                "upgrade_entity": self._text(upgrade.get("entity")) or False,
                "upgrade_from_plan": self._text(upgrade.get("from_plan")) or False,
                "upgrade_to_plan": self._text(upgrade.get("to_plan")) or False,
            })
        elif kind == "upgrade":
            raise ApiError(422, "An upgrade needs an 'upgrade' block: {entity, from_plan, to_plan}",
                           {"field": "upgrade"})
        if values["period_start"] and values["period_end"] and values["period_end"] < values["period_start"]:
            raise ApiError(422, "'period_end' is before 'period_start'", {"field": "period_end"})
        return values

    @api.model
    def api_upsert_order(self, payload, kind=None):
        """Create or update an order. ``kind`` is fixed by the dedicated
        endpoints (/renewals, /packs, /upgrades, /migrations); /orders reads it
        from the body and defaults to onboarding."""
        self._require_dict(payload, "request body")
        number = self._text(payload.get("order_number"))
        if not number:
            raise ApiError(422, "'order_number' is required", {"field": "order_number"})
        body_kind = payload.get("kind")
        if kind and body_kind not in (None, "", kind):
            raise ApiError(422, "This endpoint takes kind '%s' only; the body says '%s'" % (kind, body_kind),
                           {"field": "kind", "value": body_kind})
        kind = kind or self._choice(body_kind, "kind", ORDER_KIND, "onboarding")
        customer = payload.get("customer") or {}
        self._require_dict(customer, "'customer'")
        related_ref = self._text(payload.get("related_order_number"))
        if related_ref and related_ref == number:
            raise ApiError(422, "'related_order_number' cannot be the order itself", {"field": "related_order_number"})
        existing = self.env["einv.v2.order"].sudo().search([("name", "=", number)], limit=1)
        if existing and existing.kind != kind:
            raise ApiError(409, "Order '%s' already exists with kind '%s' and cannot become '%s'" % (
                number, existing.kind, kind), {"order_number": number, "kind": existing.kind})
        values = dict(self._kind_values(payload, kind), **{
            "external_id": self._text(payload.get("external_id")) or False,
            "order_date": self._date(payload.get("order_date"), "order_date"),
            "status": self._choice(payload.get("status"), "status", ORDER_STATUS, "confirmed"),
            "reference": self._text(payload.get("reference")) or False,
            "notes": self._text(payload.get("notes")) or False,
            "currency_id": self._currency(payload.get("currency")).id,
            "customer_name": self._text(customer.get("name")) or False,
            "customer_ref": self._text(customer.get("id") or customer.get("external_id")) or False,
            "customer_trn": self._text(customer.get("trn")) or False,
            "customer_peppol_id": self._text(customer.get("peppol_id")) or False,
            "customer_email": self._text(customer.get("email")) or False,
            "customer_phone": self._text(customer.get("phone")) or False,
            "customer_address": self._text(customer.get("address")) or False,
            "raw_payload": payload,
            "last_synced_at": fields.Datetime.now(),
        })
        lines_given = "lines" in payload
        lines = payload.get("lines") or []
        if not isinstance(lines, list):
            raise ApiError(400, "'lines' must be a list")
        if len(lines) > MAX_LINES:
            raise ApiError(413, "An order can carry at most %d lines" % MAX_LINES)

        created_products, reused_products, line_values = [], [], []
        for index, line in enumerate(lines):
            self._require_dict(line, "lines[%d]" % index)
            product_data = line.get("product")
            if product_data is None:  # flat line: product fields on the line itself
                product_data = {k: line.get(k) for k in ("code", "sku", "name", "description", "uom",
                                                         "unit", "unit_price", "price", "tax_rate")}
            product, created = self._upsert_product(product_data, "lines[%d].product" % index)
            (created_products if created else reused_products).append(product.code or product.name)
            line_values.append(self._line_values(line, index, product))

        Order = self.env["einv.v2.order"].sudo()
        order = existing
        created = not order
        if created:
            order = Order.create(dict(values, name=number,
                                      line_ids=[(0, 0, v) for v in line_values]))
            # follow-on orders sent before their parent get linked when it lands
            Order.search([("related_order_ref", "=", number), ("related_order_id", "=", False)]).write(
                {"related_order_id": order.id})
        else:
            if lines_given:  # the order's lines are replaced by the ones sent
                values["line_ids"] = [(5, 0, 0)] + [(0, 0, v) for v in line_values]
            order.write(values)
        return {
            "created": created,
            "order": self._order_dict(order),
            "products_created": created_products,
            "products_reused": reused_products,
        }

    # ------------------------------------------------------------- invoices
    @api.model
    def api_upsert_invoice(self, payload):
        self._require_dict(payload, "request body")
        number = self._text(payload.get("invoice_number"))
        if not number:
            raise ApiError(422, "'invoice_number' is required", {"field": "invoice_number"})
        order_number = self._text(payload.get("order_number"))
        if not order_number:
            raise ApiError(422, "'order_number' is required", {"field": "order_number"})
        order = self.env["einv.v2.order"].sudo().search([("name", "=", order_number)], limit=1)
        if not order:
            raise ApiError(404, "Order '%s' not found - send the order before its invoice" % order_number,
                           {"order_number": order_number})
        Invoice = self.env["einv.v2.invoice"].sudo()
        invoice = Invoice.search([("name", "=", number)], limit=1)
        if invoice and invoice.order_id != order:
            raise ApiError(409, "Invoice '%s' already belongs to order '%s'" % (number, invoice.order_id.name),
                           {"invoice_number": number, "order_number": invoice.order_id.name})
        untaxed = self._number(payload.get("amount_untaxed"), "amount_untaxed")
        tax = self._number(payload.get("amount_tax"), "amount_tax")
        values = {
            "order_id": order.id,
            "external_id": self._text(payload.get("external_id")) or False,
            "invoice_date": self._date(payload.get("invoice_date"), "invoice_date"),
            "due_date": self._date(payload.get("due_date"), "due_date"),
            "status": self._choice(payload.get("status"), "status", INVOICE_STATE, "issued"),
            "currency_id": self._currency(payload.get("currency")).id if payload.get("currency")
            else order.currency_id.id,
            "amount_untaxed": untaxed,
            "amount_tax": tax,
            "amount_total": self._number(payload.get("amount_total"), "amount_total", untaxed + tax),
            "notes": self._text(payload.get("notes")) or False,
            "raw_payload": payload,
            "last_synced_at": fields.Datetime.now(),
        }
        created = not invoice
        if created:
            invoice = Invoice.create(dict(values, name=number))
        else:
            invoice.write(values)
        payments = payload.get("payments") or []
        if not isinstance(payments, list):
            raise ApiError(400, "'payments' must be a list")
        payment_results = [self._register_payment(invoice, p, "payments[%d]" % i)
                           for i, p in enumerate(payments)]
        # Posting to Accounting never fails the call: a problem stays on the
        # invoice (accounting.state = error) and the cron retries it.
        invoice._v2_sync_accounting()
        payment_results = [dict(r, accounting=self._accounting_dict(invoice.payment_ids.filtered(
            lambda p, r=r: p.id == r.get("id")))) if r.get("id") else r for r in payment_results]
        return {"created": created, "invoice": self._invoice_dict(invoice),
                "payments": payment_results, "order": self._order_summary(order)}

    # ------------------------------------------------------------- payments
    def _register_payment(self, invoice, data, path="payment"):
        self._require_dict(data, path)
        if invoice.status == "cancelled":
            raise ApiError(409, "Invoice '%s' is cancelled and cannot take a payment" % invoice.name)
        reference = self._text(data.get("reference")) or False
        Payment = self.env["einv.v2.payment"].sudo()
        if reference:
            existing = Payment.search([("invoice_id", "=", invoice.id), ("reference", "=", reference)], limit=1)
            if existing:
                return dict(self._payment_dict(existing), created=False, duplicate=True)
        amount_given = data.get("amount") not in (None, "")
        amount = self._number(data.get("amount"), path + ".amount", invoice.amount_due)
        if not amount_given and invoice.amount_due <= EPS:
            return {"created": False, "already_paid": True, "invoice_number": invoice.name}
        if amount <= 0:
            raise ApiError(422, "%s.amount must be greater than zero" % path, {"field": path + ".amount"})
        payment = Payment.create({
            "invoice_id": invoice.id,
            "reference": reference,
            "payment_date": self._date(data.get("payment_date"), path + ".payment_date")
            or fields.Date.context_today(self),
            "amount": amount,
            "method": self._text(data.get("method")) or False,
            "notes": self._text(data.get("notes")) or False,
            "raw_payload": data,
        })
        return dict(self._payment_dict(payment), created=True, duplicate=False)

    @api.model
    def api_reverse_payment(self, payload):
        """Undo a payment (refund, chargeback, bounced transfer).

        Nothing is deleted: a reversal row with a negative amount is added,
        pointing at the original, so the invoice's paid / due figures go back
        up and the trail stays complete. One reversal per payment, so a retry
        is answered with the reversal already recorded.
        """
        self._require_dict(payload, "request body")
        number = self._text(payload.get("invoice_number"))
        reference = self._text(payload.get("reference"))
        if not number:
            raise ApiError(422, "'invoice_number' is required", {"field": "invoice_number"})
        if not reference:
            raise ApiError(422, "'reference' (the original payment's reference) is required",
                           {"field": "reference"})
        invoice = self.env["einv.v2.invoice"].sudo().search([("name", "=", number)], limit=1)
        if not invoice:
            raise ApiError(404, "Invoice '%s' not found" % number, {"invoice_number": number})
        Payment = self.env["einv.v2.payment"].sudo()
        original = Payment.search([("invoice_id", "=", invoice.id), ("reference", "=", reference),
                                   ("is_reversal", "=", False)], limit=1)
        if not original:
            raise ApiError(404, "No payment '%s' on invoice '%s'" % (reference, number),
                           {"invoice_number": number, "reference": reference})
        if original.reversal_ids:
            return {"reversal": dict(self._payment_dict(original.reversal_ids[:1]), created=False, duplicate=True),
                    "invoice": self._invoice_dict(invoice), "order": self._order_summary(invoice.order_id)}
        amount = self._number(payload.get("amount"), "amount", original.amount)
        if amount <= 0 or amount > original.amount + EPS:
            raise ApiError(422, "'amount' must be above zero and at most the original %.2f" % original.amount,
                           {"field": "amount", "value": payload.get("amount")})
        reversal = Payment.create({
            "invoice_id": invoice.id,
            "reference": self._text(payload.get("reversal_reference")) or (reference + "-REV"),
            "payment_date": self._date(payload.get("reversal_date"), "reversal_date")
            or fields.Date.context_today(self),
            "amount": -amount,
            "method": original.method or False,
            "notes": self._text(payload.get("reason")) or False,
            "is_reversal": True,
            "reversal_of_id": original.id,
            "raw_payload": payload,
        })
        reversal._v2_sync_accounting()
        return {"reversal": dict(self._payment_dict(reversal), created=True, duplicate=False),
                "invoice": self._invoice_dict(invoice), "order": self._order_summary(invoice.order_id)}

    @api.model
    def api_register_payment(self, payload):
        """Record a payment, or mark the invoice paid in full when no amount is sent."""
        self._require_dict(payload, "request body")
        number = self._text(payload.get("invoice_number"))
        if not number:
            raise ApiError(422, "'invoice_number' is required", {"field": "invoice_number"})
        invoice = self.env["einv.v2.invoice"].sudo().search([("name", "=", number)], limit=1)
        if not invoice:
            raise ApiError(404, "Invoice '%s' not found" % number, {"invoice_number": number})
        result = self._register_payment(invoice, payload)
        if result.get("created"):
            invoice.payment_ids.filtered(lambda p: p.id == result["id"])._v2_sync_accounting()
            result = dict(result, **self._payment_dict(invoice.payment_ids.filtered(
                lambda p: p.id == result["id"])))
        return {"payment": result, "invoice": self._invoice_dict(invoice),
                "order": self._order_summary(invoice.order_id)}

    # ---------------------------------------------------------------- reads
    @api.model
    def api_get_order(self, number):
        order = self.env["einv.v2.order"].sudo().search([("name", "=", self._text(number))], limit=1)
        if not order:
            raise ApiError(404, "Order '%s' not found" % number, {"order_number": number})
        return {"order": self._order_dict(order)}

    @api.model
    def api_get_invoice(self, number):
        invoice = self.env["einv.v2.invoice"].sudo().search([("name", "=", self._text(number))], limit=1)
        if not invoice:
            raise ApiError(404, "Invoice '%s' not found" % number, {"invoice_number": number})
        return {"invoice": self._invoice_dict(invoice), "order": self._order_summary(invoice.order_id)}

    @api.model
    def api_get_product(self, code):
        product = self.env["einv.v2.product"].sudo().with_context(active_test=False).search(
            [("code_key", "=", normalise(code))], limit=1)
        if not product:
            raise ApiError(404, "Product '%s' not found" % code, {"code": code})
        return {"product": self._product_dict(product)}

    # ------------------------------------------------------------ serialise
    @staticmethod
    def _iso(value):
        return fields.Date.to_string(value) if value else None

    def _product_dict(self, p):
        return {"id": p.id, "code": p.code or None, "name": p.name, "description": p.description or None,
                "uom": p.uom or None, "unit_price": p.unit_price, "tax_rate": p.tax_rate}

    def _payment_dict(self, pay):
        return {"id": pay.id, "invoice_number": pay.invoice_id.name, "reference": pay.reference or None,
                "payment_date": self._iso(pay.payment_date), "amount": pay.amount, "method": pay.method or None,
                "is_reversal": pay.is_reversal, "reverses": pay.reversal_of_id.reference or None,
                "reversed": pay.reversed, "accounting": self._accounting_dict(pay)}

    @staticmethod
    def _accounting_dict(rec):
        """Where the record stands in Accounting: state (pending / synced /
        error / skipped), the Odoo document number, and the reason when it is
        not posted."""
        if not rec:
            return None
        doc = rec.account_move_id if rec._name == "einv.v2.invoice" else rec.account_payment_id
        return {"state": rec.accounting_state, "document": doc.name or None,
                "note": rec.accounting_note or None}

    def _invoice_dict(self, inv):
        return {
            "id": inv.id, "invoice_number": inv.name, "order_number": inv.order_id.name,
            "invoice_date": self._iso(inv.invoice_date), "due_date": self._iso(inv.due_date),
            "status": inv.status, "currency": inv.currency_id.name,
            "amount_untaxed": inv.amount_untaxed, "amount_tax": inv.amount_tax,
            "amount_total": inv.amount_total, "amount_paid": inv.amount_paid, "amount_due": inv.amount_due,
            "payment_state": inv.payment_state, "paid_date": self._iso(inv.paid_date),
            "accounting": self._accounting_dict(inv),
            "payments": [self._payment_dict(p) for p in inv.payment_ids],
        }

    def _order_summary(self, o):
        return {
            "id": o.id, "order_number": o.name, "kind": o.kind, "status": o.status, "currency": o.currency_id.name,
            "amount_total": o.amount_total, "amount_invoiced": o.amount_invoiced,
            "amount_paid": o.amount_paid, "amount_due": o.amount_due,
            "invoice_status": o.invoice_status, "payment_status": o.payment_status,
        }

    def _order_dict(self, o):
        data = self._order_summary(o)
        data.update({
            "external_id": o.external_id or None, "order_date": self._iso(o.order_date),
            "group_id": o.group_ref or None, "subscription_id": o.subscription_ref or None,
            "related_order_number": o.related_order_ref or None,
            "period_start": self._iso(o.period_start), "period_end": self._iso(o.period_end),
            "upgrade": ({"entity": o.upgrade_entity or None, "from_plan": o.upgrade_from_plan or None,
                         "to_plan": o.upgrade_to_plan or None}
                        if (o.upgrade_entity or o.upgrade_from_plan or o.upgrade_to_plan) else None),
            "reference": o.reference or None, "notes": o.notes or None,
            "customer": {"name": o.customer_name or None, "id": o.customer_ref or None,
                         "trn": o.customer_trn or None, "peppol_id": o.customer_peppol_id or None,
                         "email": o.customer_email or None, "phone": o.customer_phone or None,
                         "address": o.customer_address or None},
            "amount_untaxed": o.amount_untaxed, "amount_tax": o.amount_tax,
            "lines": [{
                "product_code": line.product_id.code or None, "product_name": line.product_id.name,
                "description": line.description or None, "quantity": line.quantity,
                "uom": line.uom or None, "unit_price": line.unit_price, "discount": line.discount,
                "tax_rate": line.tax_rate, "subtotal": line.subtotal, "tax_amount": line.tax_amount,
                "total": line.total,
            } for line in o.line_ids],
            "invoices": [self._invoice_dict(inv) for inv in o.invoice_ids],
            "aml_review": {
                "required": o.kind in ("onboarding", "migration"),
                "reference": o.aml_review_id.name or None,
                "state": o.aml_review_id.state or None,
                "aml_reference": o.aml_review_id.aml_request_id.name or None,
                "aml_status": o.aml_review_id.aml_request_id.state or None,
            },
        })
        return data

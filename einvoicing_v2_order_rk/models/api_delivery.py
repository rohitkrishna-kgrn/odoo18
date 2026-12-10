# -*- coding: utf-8 -*-
"""POST /gap-assessments and POST /projects, plus their GET.

Both are upserts keyed by the middleware's own reference (GAP-<year>-<6>,
PRJ-<year>-<6>). A repeat refreshes the commercial and customer fields and
leaves every delivery field alone: the stage, consultant, dates, notes and
the ERP details a consultant typed.
"""
from odoo import api, fields, models

from .api_service import ApiError
from .delivery import COMMERCIAL_STATUS, ERP_SYSTEMS

DELIVERY_KINDS = {
    "gap": {"model": "einv.v2.gap.assessment", "prefix": "GAP-", "label": "Gap assessment",
            "key": "gap_assessment"},
    "project": {"model": "einv.v2.project", "prefix": "PRJ-", "label": "Project", "key": "project"},
}
# Filled from the payload only while blank in Odoo (consultants own them).
ERP_DETAIL_FIELDS = {
    "version": "erp_version",
    "hosting": "erp_hosting",
}
ERP_CONTACT_FIELDS = {"name": "erp_contact_name", "email": "erp_contact_email", "phone": "erp_contact_phone"}


class EinvV2ApiDelivery(models.AbstractModel):
    _inherit = "einv.v2.api"

    # ------------------------------------------------------------- parsing
    def _flatten_address(self, value, path):
        if value in (None, "", False):
            return False
        if isinstance(value, str):
            return value.strip() or False
        if isinstance(value, dict):
            order = ("line1", "line2", "street", "building", "area", "city", "emirate", "state",
                     "po_box", "postal_code", "zip", "country")
            parts = [self._text(value.get(k)) for k in order if self._text(value.get(k))]
            # keys outside the usual set are kept too, never dropped silently
            parts += [self._text(v) for k, v in value.items()
                      if k not in order and self._text(v) and not isinstance(v, (dict, list))]
            return "\n".join(parts) or False
        if isinstance(value, list):
            return "\n".join(self._text(v) for v in value if self._text(v)) or False
        raise ApiError(422, "'%s' must be a string or an object" % path, {"field": path})

    def _service_values(self, service, currency):
        self._require_dict(service, "'service'")
        product, _created = self._upsert_product(
            {k: service.get(k) for k in ("code", "sku", "name", "description", "unit_price", "price",
                                         "tax_rate")}, "service")
        qty = self._number(service.get("quantity", service.get("qty")), "service.quantity", 1.0)
        price = self._number(service.get("unit_price", service.get("price")), "service.unit_price")
        rate = self._number(service.get("tax_rate"), "service.tax_rate")
        subtotal = self._number(service.get("subtotal"), "service.subtotal", round(qty * price, 2))
        tax = self._number(service.get("tax_amount"), "service.tax_amount", round(subtotal * rate / 100.0, 2))
        return {
            "product_id": product.id,
            "service_code": product.code or self._text(service.get("code")) or False,
            "service_name": self._text(service.get("name")) or product.name,
            "service_quantity": qty,
            "service_unit_price": price,
            "service_tax_rate": rate,
            "service_subtotal": subtotal,
            "service_tax_amount": tax,
            "service_total": self._number(service.get("total"), "service.total", round(subtotal + tax, 2)),
            "currency_id": currency.id,
        }

    def _entity_values(self, entity):
        self._require_dict(entity, "'entity'")
        legal_name = self._text(entity.get("legal_name") or entity.get("name"))
        if not legal_name:
            raise ApiError(422, "'entity.legal_name' is required", {"field": "entity.legal_name"})
        contact = entity.get("contact") or {}
        self._require_dict(contact, "'entity.contact'")
        return {
            "entity_legal_name": legal_name,
            "entity_trn": self._text(entity.get("trn")) or False,
            "entity_peppol_id": self._text(entity.get("peppol_id")) or False,
            "entity_trade_licence": self._text(entity.get("trade_licence") or entity.get("trade_license")) or False,
            "entity_nature_of_business": self._text(entity.get("nature_of_business")) or False,
            "entity_address": self._flatten_address(entity.get("address"), "entity.address"),
            "contact_name": self._text(contact.get("name")) or False,
            "contact_designation": self._text(contact.get("designation")) or False,
            "contact_email": self._text(contact.get("email")) or False,
            "contact_phone": self._text(contact.get("phone")) or False,
            "emaratax_email": self._text(entity.get("emaratax_email")) or False,
            "plan": self._text(entity.get("plan")) or False,
        }

    # ------------------------------------------------------------- upsert
    def _upsert_delivery(self, payload, kind):
        spec = DELIVERY_KINDS[kind]
        self._require_dict(payload, "request body")
        reference = self._text(payload.get("reference"))
        if not reference:
            raise ApiError(422, "'reference' is required", {"field": "reference"})
        if not reference.upper().startswith(spec["prefix"]):
            raise ApiError(422, "%s references start with '%s' (got '%s')" % (spec["label"], spec["prefix"],
                                                                              reference),
                           {"field": "reference", "value": reference})
        order_number = self._text(payload.get("order_number"))
        if not order_number:
            raise ApiError(422, "'order_number' is required", {"field": "order_number"})
        invoice_number = self._text(payload.get("invoice_number"))
        if not invoice_number:
            raise ApiError(422, "'invoice_number' is required", {"field": "invoice_number"})
        order = self.env["einv.v2.order"].sudo().search([("name", "=", order_number)], limit=1)
        if not order:
            raise ApiError(404, "Order '%s' not found - send the order before its %s" % (
                order_number, spec["label"].lower()), {"order_number": order_number})
        invoice = self.env["einv.v2.invoice"].sudo().search([("name", "=", invoice_number)], limit=1)
        if not invoice:
            raise ApiError(404, "Invoice '%s' not found - send the invoice before its %s" % (
                invoice_number, spec["label"].lower()), {"invoice_number": invoice_number})
        if invoice.order_id != order:
            raise ApiError(409, "Invoice '%s' belongs to order '%s', not '%s'" % (
                invoice_number, invoice.order_id.name, order_number),
                {"invoice_number": invoice_number, "order_number": invoice.order_id.name})
        if "entity" not in payload:
            raise ApiError(422, "'entity' is required", {"field": "entity"})
        if "service" not in payload:
            raise ApiError(422, "'service' is required", {"field": "service"})

        currency = invoice.currency_id or order.currency_id
        values = {
            "status": self._choice(payload.get("status"), "status", COMMERCIAL_STATUS, "sold"),
            "order_id": order.id,
            "order_number": order.name,
            "invoice_id": invoice.id,
            "invoice_number": invoice.name,
            "application_ref": self._text(payload.get("application_reference")) or False,
            "group_ref": self._text(payload.get("group_id")) or False,
            "subscription_ref": self._text(payload.get("subscription_id")) or False,
            "raw_payload": payload,
            "last_synced_at": fields.Datetime.now(),
        }
        values.update(self._entity_values(payload.get("entity")))
        values.update(self._service_values(payload.get("service"), currency))

        erp = payload.get("erp")
        filler = {}  # Odoo-owned ERP details: only fill blanks
        if kind == "project":
            if not isinstance(erp, dict):
                raise ApiError(422, "A project needs an 'erp' block with 'system'", {"field": "erp"})
            values["erp_system"] = self._choice(erp.get("system"), "erp.system", ERP_SYSTEMS, None)
            if not values["erp_system"]:
                raise ApiError(422, "'erp.system' is required: one of %s" % ", ".join(c[0] for c in ERP_SYSTEMS),
                               {"field": "erp.system"})
            for key, fname in ERP_DETAIL_FIELDS.items():
                if self._text(erp.get(key)):
                    filler[fname] = self._text(erp.get(key))
            contact = erp.get("technical_contact") or {}
            self._require_dict(contact, "'erp.technical_contact'")
            for key, fname in ERP_CONTACT_FIELDS.items():
                if self._text(contact.get(key)):
                    filler[fname] = self._text(contact.get(key))

        Model = self.env[spec["model"]].sudo()
        record = Model.search([("name", "=", reference)], limit=1)
        created = not record
        if created:
            values.update(filler)
            if values["status"] == "cancelled":
                values["cancelled_at"] = fields.Datetime.now()
            record = Model.create(dict(values, name=reference))
            # only a brand-new record is announced; resyncs stay quiet
            self.env["einv.v2.notify.config"]._notify_new_delivery(record, kind)
        else:
            if values["status"] == "cancelled" and record.status != "cancelled":
                values["cancelled_at"] = fields.Datetime.now()
            elif values["status"] != "cancelled":
                values["cancelled_at"] = False
            values.update({f: v for f, v in filler.items() if not record[f]})
            record.write(values)
        return {"created": created, spec["key"]: self._delivery_dict(record, kind)}

    @api.model
    def api_upsert_gap_assessment(self, payload):
        return self._upsert_delivery(payload, "gap")

    @api.model
    def api_upsert_project(self, payload):
        return self._upsert_delivery(payload, "project")

    @api.model
    def api_get_delivery(self, kind, reference):
        spec = DELIVERY_KINDS[kind]
        record = self.env[spec["model"]].sudo().search([("name", "=", self._text(reference))], limit=1)
        if not record:
            raise ApiError(404, "%s '%s' not found" % (spec["label"], reference), {"reference": reference})
        return {spec["key"]: self._delivery_dict(record, kind)}

    # ----------------------------------------------------------- serialise
    def _delivery_dict(self, r, kind):
        data = {
            "id": r.id, "reference": r.name, "status": r.status,
            "delivery_status": r.stage_id.code or None,
            "order_number": r.order_number, "invoice_number": r.invoice_number,
            "application_reference": r.application_ref or None, "group_id": r.group_ref or None,
            "subscription_id": r.subscription_ref or None,
            "entity": {
                "legal_name": r.entity_legal_name, "trn": r.entity_trn or None,
                "peppol_id": r.entity_peppol_id or None, "trade_licence": r.entity_trade_licence or None,
                "nature_of_business": r.entity_nature_of_business or None, "address": r.entity_address or None,
                "contact": {"name": r.contact_name or None, "designation": r.contact_designation or None,
                            "email": r.contact_email or None, "phone": r.contact_phone or None},
                "emaratax_email": r.emaratax_email or None, "plan": r.plan or None,
            },
            "service": {
                "code": r.service_code or None, "name": r.service_name or None, "quantity": r.service_quantity,
                "unit_price": r.service_unit_price, "tax_rate": r.service_tax_rate,
                "subtotal": r.service_subtotal, "tax_amount": r.service_tax_amount, "total": r.service_total,
                "currency": r.currency_id.name,
            },
            # Odoo's side: read it, never send it.
            "delivery": {
                "status": r.stage_id.code or None, "status_label": r.stage_id.name or None,
                "delivered": r.stage_id.is_done, "consultant": r.consultant_id.name or None,
                "start_date": self._iso(r.start_date), "target_date": self._iso(r.target_date),
                "completed_date": self._iso(r.completed_date),
            },
        }
        if kind == "project":
            data["erp"] = {
                "system": r.erp_system, "version": r.erp_version or None, "hosting": r.erp_hosting or None,
                "technical_contact": {"name": r.erp_contact_name or None, "email": r.erp_contact_email or None,
                                      "phone": r.erp_contact_phone or None},
            }
        return data

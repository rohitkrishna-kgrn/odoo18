# -*- coding: utf-8 -*-
"""HTTP endpoints for the eInvoicing middleware.

Each route checks the static token, parses JSON, calls einv.v2.api, and logs
the call. The service runs inside a savepoint, so a failed request leaves
nothing half-written, while its log row is still kept.
"""
import json
import logging
import time
from functools import wraps

import psycopg2

from odoo import http
from odoo.http import request

from ..models.api_service import ApiError
from ..models.api_settings import API_PREFIX

_logger = logging.getLogger(__name__)
MAX_BODY = 5 * 1024 * 1024
LOG_LIMIT = 100000


def _json_response(status, body):
    return request.make_response(
        json.dumps(body, default=str),
        headers=[("Content-Type", "application/json; charset=utf-8"), ("Cache-Control", "no-store")],
        status=status)


def _presented_token():
    auth = request.httprequest.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.httprequest.headers.get("X-Api-Key", "").strip()


def api_endpoint(reference_key=None):
    """Wrap a route: token -> JSON body -> service in a savepoint -> log."""
    def decorator(func):
        @wraps(func)
        def wrapper(self, **kwargs):
            started = time.monotonic()
            httpreq = request.httprequest
            raw = httpreq.get_data(cache=True, as_text=True) if httpreq.method == "POST" else ""
            body, status, error, reference = None, 200, None, None
            env = request.env(su=True)
            service = env["einv.v2.api"]
            try:
                if not service._check_token(_presented_token()):
                    raise ApiError(401, "Missing or invalid API token")
                payload = None
                if httpreq.method == "POST":
                    if len(raw) > MAX_BODY:
                        raise ApiError(413, "Request body is larger than 5 MB")
                    try:
                        payload = json.loads(raw or "null")
                    except ValueError as exc:
                        raise ApiError(400, "Body is not valid JSON: %s" % exc)
                    if isinstance(payload, dict) and reference_key:
                        reference = payload.get(reference_key)
                else:
                    reference = kwargs.get(reference_key) if reference_key else None
                with env.cr.savepoint():
                    result = func(self, service, payload, **kwargs)
                body = dict(result, success=True)
            except ApiError as exc:
                status, error = exc.status, exc.message
                body = {"success": False, "error": exc.message, "details": exc.details}
            except psycopg2.IntegrityError:
                status, error = 409, "Conflicting write (the same record was sent twice at once) - retry"
                body = {"success": False, "error": error}
            except Exception as exc:  # never leak a traceback to the caller
                _logger.exception("Einvoicing V2 API failure on %s", httpreq.path)
                status, error = 500, "Internal error: %s" % exc.__class__.__name__
                body = {"success": False, "error": error}
            try:
                env["einv.v2.api.log"].create({
                    "endpoint": httpreq.path, "method": httpreq.method,
                    "status_code": status, "success": status < 400,
                    "reference": str(reference)[:200] if reference else False,
                    "error": error or False,
                    "request_body": (raw or httpreq.query_string.decode())[:LOG_LIMIT] or False,
                    "response_body": json.dumps(body, default=str)[:LOG_LIMIT],
                    "remote_addr": httpreq.remote_addr,
                    "duration_ms": int((time.monotonic() - started) * 1000),
                })
            except Exception:
                _logger.exception("Einvoicing V2 API: could not write the call log")
            return _json_response(status, body)
        return wrapper
    return decorator


ROUTE = dict(type="http", auth="public", csrf=False, save_session=False)


class EinvoicingV2Api(http.Controller):

    @http.route(API_PREFIX + "/ping", methods=["GET"], **ROUTE)
    @api_endpoint()
    def ping(self, service, payload, **kwargs):
        return {"message": "Token accepted", "database": request.env.cr.dbname}

    @http.route(API_PREFIX + "/products", methods=["POST"], **ROUTE)
    @api_endpoint()
    def products_upsert(self, service, payload, **kwargs):
        return service.api_upsert_products(payload)

    @http.route(API_PREFIX + "/products", methods=["GET"], **ROUTE)
    @api_endpoint("code")
    def products_get(self, service, payload, code=None, **kwargs):
        if not code:
            raise ApiError(400, "Pass ?code=<product code>")
        return service.api_get_product(code)

    @http.route(API_PREFIX + "/orders", methods=["POST"], **ROUTE)
    @api_endpoint("order_number")
    def orders_upsert(self, service, payload, **kwargs):
        return service.api_upsert_order(payload)

    # One endpoint per follow-on kind. Each is an order upsert with the kind
    # fixed, so a renewal can never land as a first purchase by a missing field.
    @http.route(API_PREFIX + "/renewals", methods=["POST"], **ROUTE)
    @api_endpoint("order_number")
    def renewals_upsert(self, service, payload, **kwargs):
        return service.api_upsert_order(payload, kind="renewal")

    @http.route(API_PREFIX + "/packs", methods=["POST"], **ROUTE)
    @api_endpoint("order_number")
    def packs_upsert(self, service, payload, **kwargs):
        return service.api_upsert_order(payload, kind="pack")

    @http.route(API_PREFIX + "/upgrades", methods=["POST"], **ROUTE)
    @api_endpoint("order_number")
    def upgrades_upsert(self, service, payload, **kwargs):
        return service.api_upsert_order(payload, kind="upgrade")

    @http.route(API_PREFIX + "/migrations", methods=["POST"], **ROUTE)
    @api_endpoint("order_number")
    def migrations_upsert(self, service, payload, **kwargs):
        return service.api_upsert_order(payload, kind="migration")

    @http.route(API_PREFIX + "/orders", methods=["GET"], **ROUTE)
    @api_endpoint("order_number")
    def orders_get(self, service, payload, order_number=None, **kwargs):
        if not order_number:
            raise ApiError(400, "Pass ?order_number=<order number>")
        return service.api_get_order(order_number)

    @http.route(API_PREFIX + "/invoices", methods=["POST"], **ROUTE)
    @api_endpoint("invoice_number")
    def invoices_upsert(self, service, payload, **kwargs):
        return service.api_upsert_invoice(payload)

    @http.route(API_PREFIX + "/invoices", methods=["GET"], **ROUTE)
    @api_endpoint("invoice_number")
    def invoices_get(self, service, payload, invoice_number=None, **kwargs):
        if not invoice_number:
            raise ApiError(400, "Pass ?invoice_number=<invoice number>")
        return service.api_get_invoice(invoice_number)

    @http.route(API_PREFIX + "/payments/reverse", methods=["POST"], **ROUTE)
    @api_endpoint("invoice_number")
    def payments_reverse(self, service, payload, **kwargs):
        return service.api_reverse_payment(payload)

    @http.route(API_PREFIX + "/payments", methods=["POST"], **ROUTE)
    @api_endpoint("invoice_number")
    def payments_create(self, service, payload, **kwargs):
        return service.api_register_payment(payload)

    # Gap assessments and connector projects: commercial facts from the
    # middleware, delivery owned by Odoo (a resync never touches it).
    @http.route(API_PREFIX + "/gap-assessments", methods=["POST"], **ROUTE)
    @api_endpoint("reference")
    def gap_assessments_upsert(self, service, payload, **kwargs):
        return service.api_upsert_gap_assessment(payload)

    @http.route(API_PREFIX + "/gap-assessments", methods=["GET"], **ROUTE)
    @api_endpoint("reference")
    def gap_assessments_get(self, service, payload, reference=None, **kwargs):
        if not reference:
            raise ApiError(400, "Pass ?reference=<GAP reference>")
        return service.api_get_delivery("gap", reference)

    @http.route(API_PREFIX + "/projects", methods=["POST"], **ROUTE)
    @api_endpoint("reference")
    def projects_upsert(self, service, payload, **kwargs):
        return service.api_upsert_project(payload)

    @http.route(API_PREFIX + "/projects", methods=["GET"], **ROUTE)
    @api_endpoint("reference")
    def projects_get(self, service, payload, reference=None, **kwargs):
        if not reference:
            raise ApiError(400, "Pass ?reference=<PRJ reference>")
        return service.api_get_delivery("project", reference)

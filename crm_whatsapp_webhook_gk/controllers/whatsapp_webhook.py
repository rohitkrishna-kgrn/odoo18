"""Public endpoint called by the Meta WhatsApp Cloud API."""
import json
import logging
import re

from odoo import SUPERUSER_ID, http
from odoo.http import request

_logger = logging.getLogger(__name__)

WEBHOOK_ROUTE = '/crm/whatsapp/webhook'
# Meta documents 3 MB as the largest webhook payload.
MAX_PAYLOAD = 3 * 1024 * 1024


class VerifyTokenLogFilter(logging.Filter):
    """Meta sends the verify token in the query string, which the HTTP server
    writes to the Odoo log. Mask it before the line is formatted."""

    _token = re.compile(r'(hub(?:\.|%2e)verify_token=)[^&\s"]*', re.IGNORECASE)

    def _mask(self, value):
        return self._token.sub(r'\1***', value) if isinstance(value, str) else value

    def filter(self, record):
        record.msg = self._mask(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(self._mask(arg) for arg in record.args)
        return True


logging.getLogger('werkzeug').addFilter(VerifyTokenLogFilter())


class WhatsappWebhookController(http.Controller):

    def _get_config(self):
        env = request.env(user=SUPERUSER_ID)
        return env['crm.whatsapp.config']._get_config()

    def _reply(self, body, status=200):
        return request.make_response(
            body, headers=[('Content-Type', 'text/plain; charset=utf-8')], status=status)

    @http.route(WEBHOOK_ROUTE, type='http', auth='public', methods=['GET'],
                csrf=False, save_session=False)
    def whatsapp_verify(self, **params):
        """Meta's one-off check when the callback URL is saved."""
        config = self._get_config()
        if not config or not config.is_active:
            return self._reply('Webhook disabled', 503)
        if (params.get('hub.mode') != 'subscribe'
                or not config._check_token(params.get('hub.verify_token'))):
            _logger.warning("WhatsApp webhook: verification refused.")
            return self._reply('Forbidden', 403)
        return self._reply(params.get('hub.challenge') or '')

    @http.route(WEBHOOK_ROUTE, type='http', auth='public', methods=['POST'],
                csrf=False, save_session=False)
    def whatsapp_receive(self, **_params):
        config = self._get_config()
        if not config or not config.is_active:
            # Not a 200: Meta then keeps the message and retries it later.
            return self._reply('Webhook disabled', 503)
        if (request.httprequest.content_length or 0) > MAX_PAYLOAD:
            return self._reply('Payload too large', 413)

        body = request.httprequest.get_data()
        if not config._check_request(body, request.httprequest.headers):
            _logger.warning(
                "WhatsApp webhook: message refused, no valid signature or token%s.",
                "" if config.app_secret else " (App Secret is not configured)")
            return self._reply('Forbidden', 403)

        try:
            payload = json.loads(body)
        except ValueError:
            return self._reply('Invalid JSON', 400)
        if (not isinstance(payload, dict)
                or payload.get('object') != 'whatsapp_business_account'
                or not isinstance(payload.get('entry'), list)):
            return self._reply('Invalid payload', 400)

        failed = config._process_payload(payload)
        if failed:
            # Leads already created are kept; Meta re-sends the notification
            # and the message id stops those from being created twice.
            return self._reply('Processing error', 500)
        return self._reply('EVENT_RECEIVED')

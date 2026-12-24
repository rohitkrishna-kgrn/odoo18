import hashlib
import hmac
import logging
import secrets

import psycopg2

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

_logger = logging.getLogger(__name__)

WEBHOOK_PATH = '/crm/whatsapp/webhook'
MIN_TOKEN_LENGTH = 16


def _same(given, expected):
    """Constant-time comparison; an empty value never matches."""
    if not given or not expected:
        return False
    return hmac.compare_digest(str(given).encode(), str(expected).encode())


def _dicts(value):
    """The dict items of a list, whatever the payload really holds."""
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


class CrmWhatsappConfig(models.Model):
    _name = 'crm.whatsapp.config'
    _description = 'WhatsApp Webhook Configuration'

    name = fields.Char(default='WhatsApp Webhook', required=True)
    webhook_url = fields.Char(
        string='Webhook URL', compute='_compute_webhook_url',
        help="Paste this as the Callback URL in the Meta app.")
    access_token = fields.Char(
        string='Access Token', required=True, copy=False,
        default=lambda self: self._generate_token(),
        help="Paste this as the Verify Token in the Meta app.")
    app_secret = fields.Char(
        string='App Secret', copy=False,
        help="Meta app > App settings > Basic > App secret. Meta signs every "
             "message with it. Meta does not send the Access Token with "
             "messages, so they are refused until this is filled in.")
    is_active = fields.Boolean(
        string='Active', default=True,
        help="When off, nothing is processed. Meta keeps undelivered messages "
             "for a limited time and retries them.")
    company_id = fields.Many2one(
        'res.company', string='Company', required=True,
        default=lambda self: self.env.company,
        help="Company set on the leads created from WhatsApp.")
    lead_count = fields.Integer(string='WhatsApp Leads', compute='_compute_lead_stats')
    last_message_date = fields.Datetime(
        string='Last Message', compute='_compute_lead_stats')

    # ------------------------------------------------------------------
    # Configuration
    # ------------------------------------------------------------------
    @api.model
    def _generate_token(self):
        return secrets.token_urlsafe(32)

    @api.model
    def _get_config(self):
        return self.search([], order='id', limit=1)

    def _compute_webhook_url(self):
        for config in self:
            config.webhook_url = config.get_base_url().rstrip('/') + WEBHOOK_PATH

    def _compute_lead_stats(self):
        # sudo: a plain total for the administrator, no lead content.
        count, last = self.env['crm.lead'].sudo().with_context(active_test=False)._read_group(
            [('lead_source_type', '=', 'whatsapp')], [],
            ['__count', 'whatsapp_message_date:max'])[0]
        self.lead_count = count
        self.last_message_date = last

    @api.constrains('access_token')
    def _check_access_token(self):
        for config in self:
            token = config.access_token or ''
            if len(token) < MIN_TOKEN_LENGTH or any(char.isspace() for char in token):
                raise ValidationError(_(
                    "The Access Token needs at least %s characters and no spaces.",
                    MIN_TOKEN_LENGTH))

    def action_regenerate_token(self):
        self.ensure_one()
        self.access_token = self._generate_token()
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'warning',
                'title': _("New Access Token"),
                'message': _("Use the new token the next time you verify the webhook in Meta."),
                'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},
            },
        }

    # ------------------------------------------------------------------
    # Request validation
    # ------------------------------------------------------------------
    def _check_token(self, token):
        self.ensure_one()
        return _same(token, self.access_token)

    def _check_request(self, body, headers):
        """A message is trusted when Meta signed it with the App Secret, or
        when another sender (relay, test tool) passes the Access Token in a
        header. The token is never accepted in the URL, which gets logged."""
        self.ensure_one()
        signature = headers.get('X-Hub-Signature-256') or ''
        if self.app_secret and signature.startswith('sha256='):
            expected = hmac.new(
                self.app_secret.strip().encode(), body, hashlib.sha256).hexdigest()
            if _same(signature[7:], expected):
                return True
        scheme, _sep, bearer = (headers.get('Authorization') or '').partition(' ')
        return (self._check_token(headers.get('X-Access-Token'))
                or (scheme.lower() == 'bearer' and self._check_token(bearer.strip())))

    # ------------------------------------------------------------------
    # Processing
    # ------------------------------------------------------------------
    def _process_payload(self, payload):
        """Create the leads for one notification, which may carry several
        messages. Returns how many messages failed."""
        self.ensure_one()
        Lead = self.env['crm.lead'].with_company(self.company_id)
        failed = 0
        for entry in _dicts(payload.get('entry')):
            for change in _dicts(entry.get('changes')):
                value = change.get('value')
                # Status notifications have 'statuses' and no 'messages'.
                if change.get('field') != 'messages' or not isinstance(value, dict):
                    continue
                for message in _dicts(value.get('messages')):
                    try:
                        Lead._whatsapp_create_lead(message, value)
                    except psycopg2.OperationalError:
                        raise  # Odoo retries the whole request
                    except Exception:  # noqa: BLE001 - one bad message must not lose the others
                        failed += 1
                        _logger.exception("WhatsApp webhook: could not create a lead.")
        return failed

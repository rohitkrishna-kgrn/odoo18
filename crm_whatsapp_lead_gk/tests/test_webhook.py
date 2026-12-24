import hashlib
import hmac
import json
import logging
from datetime import datetime

from odoo.tests import HttpCase, tagged
from odoo.tools import mute_logger

from ..controllers.whatsapp_webhook import VerifyTokenLogFilter
from .common import payload

URL = '/crm/whatsapp/webhook'
CONTROLLER = 'odoo.addons.crm_whatsapp_lead_gk.controllers.whatsapp_webhook'
CONFIG = 'odoo.addons.crm_whatsapp_lead_gk.models.whatsapp_config'


@tagged('post_install', '-at_install', 'crm_whatsapp')
class TestWhatsappWebhook(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.config = cls.env['crm.whatsapp.config']._get_config()
        cls.config.write({
            'access_token': 'test-token-0123456789',
            'app_secret': 'test-app-secret', 'is_active': True})
        cls.Lead = cls.env['crm.lead'].with_context(active_test=False)

    def _post(self, data, headers=None, sign=True):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        headers = dict(headers or {}, **{'Content-Type': 'application/json'})
        if sign:
            digest = hmac.new(b'test-app-secret', body, hashlib.sha256).hexdigest()
            headers['X-Hub-Signature-256'] = 'sha256=' + digest
        return self.url_open(URL, data=body, headers=headers)

    def _get(self, token, mode='subscribe'):
        return self.url_open(
            f'{URL}?hub.mode={mode}&hub.verify_token={token}&hub.challenge=1158201444')

    def _leads(self, *message_ids):
        self.env.invalidate_all()
        return self.Lead.search([('whatsapp_message_id', 'in', message_ids)])

    # 1, 2 - verification
    def test_verification(self):
        response = self._get('test-token-0123456789')
        self.assertEqual((response.status_code, response.text), (200, '1158201444'))
        self.assertIn('text/plain', response.headers['Content-Type'])

    @mute_logger(CONTROLLER)
    def test_verification_refused(self):
        self.assertEqual(self._get('wrong').status_code, 403)
        self.assertEqual(self._get('').status_code, 403)
        self.assertEqual(self._get('test-token-0123456789', 'other').status_code, 403)
        self.assertEqual(self.url_open(URL).status_code, 403)

    # 3, 4 - text message and field mapping
    def test_text_message_creates_lead(self):
        response = self._post(payload())
        self.assertEqual(response.status_code, 200)
        lead = self._leads('ABGGFlA5Fpa')
        self.assertRecordValues(lead, [{
            'name': 'WhatsApp – test user name',
            'type': 'lead',
            'contact_name': 'test user name',
            'phone': '+16315551181',
            'user_id': False,
            'lead_source_type': 'whatsapp',
            'whatsapp_number': '16315551181',
            'whatsapp_message_type': 'text',
            'whatsapp_message_date': datetime(2017, 9, 8, 20, 36, 28),
            'whatsapp_business_number': '16505551111',
            'whatsapp_phone_number_id': '123456123',
        }])
        self.assertIn('this is a text message', lead.description)
        self.assertEqual(lead.source_id.name, 'WhatsApp')
        self.assertEqual(lead.tag_ids.mapped('name'), ['WHATSAPP'])
        self.assertEqual(lead.company_id, self.config.company_id)

    def test_message_text_is_escaped(self):
        self._post(payload({'text': {'body': '<script>x</script> 5 < 6\x00'}}))
        description = str(self._leads('ABGGFlA5Fpa').description)
        self.assertNotIn('<script', description)
        self.assertIn('5 &lt; 6', description)

    # 5, 6, 7 - duplicates and multiple messages
    def test_duplicate_message(self):
        self.assertEqual(self._post(payload()).status_code, 200)
        self.assertEqual(self._post(payload()).status_code, 200)
        self.assertEqual(len(self._leads('ABGGFlA5Fpa')), 1)

    def test_same_customer_several_messages(self):
        for message_id in ('wamid.T1', 'wamid.T2'):
            self._post(payload({'id': message_id}))
        self.assertEqual(len(self._leads('wamid.T1', 'wamid.T2')), 2)

    def test_several_customers_in_one_notification(self):
        message = {'timestamp': '1504902988', 'type': 'text', 'text': {'body': 'hi'}}
        self._post(payload(
            contacts=[{'wa_id': '9711', 'profile': {'name': 'Zqx One'}},
                      {'wa_id': '9712', 'profile': {'name': 'Zqx Two'}}],
            messages=[dict(message, id='wamid.A', **{'from': '9712'}),
                      dict(message, id='wamid.B', **{'from': '9711'})]))
        self.assertEqual(self._leads('wamid.A').contact_name, 'Zqx Two')
        self.assertEqual(self._leads('wamid.B').contact_name, 'Zqx One')

    # 8 - status-only notifications
    def test_status_notification_ignored(self):
        before = self.Lead.search_count([])
        data = payload(statuses=[{'id': 'wamid.S', 'status': 'delivered'}])
        del data['entry'][0]['changes'][0]['value']['messages']
        self.assertEqual(self._post(data).status_code, 200)
        self.assertEqual(self.Lead.search_count([]), before)

    def test_own_message_ignored(self):
        self._post(payload({'id': 'wamid.E', 'from': '16505551111'}))
        self.assertFalse(self._leads('wamid.E'))

    # 9 - missing optional fields
    @mute_logger('odoo.addons.crm_whatsapp_lead_gk.models.crm_lead')
    def test_missing_optional_fields(self):
        data = payload()
        value = data['entry'][0]['changes'][0]['value']
        value['messages'] = [{'id': 'wamid.M'}, {'type': 'text'}]
        del value['contacts'], value['metadata']
        self.assertEqual(self._post(data).status_code, 200)
        lead = self._leads('wamid.M')
        self.assertEqual(lead.name, 'WhatsApp – Unknown')
        self.assertEqual(lead.whatsapp_message_type, 'unknown')
        self.assertTrue(lead.whatsapp_message_date)
        self.assertFalse(lead.phone)

    # 10 - other message types
    def test_other_message_types(self):
        self._post(payload(messages=[
            {'id': 'wamid.I', 'from': '16315551181', 'type': 'image',
             'image': {'id': '998877', 'mime_type': 'image/jpeg', 'caption': 'my licence'}},
            {'id': 'wamid.L', 'from': '16315551181', 'type': 'location',
             'location': {'latitude': 1, 'longitude': 2}},
            {'id': 'wamid.R', 'from': '16315551181', 'type': 'interactive',
             'interactive': {'type': 'button_reply', 'button_reply': {'id': '1', 'title': 'Call me'}}},
        ]))
        image = self._leads('wamid.I')
        self.assertEqual(image.whatsapp_message_type, 'image')
        self.assertIn('my licence', image.description)
        self.assertIn('998877', image.description)
        self.assertIn('location', self._leads('wamid.L').description)
        self.assertIn('Call me', self._leads('wamid.R').description)

    # 11 - invalid payloads
    def test_invalid_payload(self):
        for body in (b'{not json', b'\xff\xfe', b'[]', b'null', b'{}', b'{"object": "page"}',
                     b'{"object": "whatsapp_business_account", "entry": 5}'):
            self.assertEqual(self._post(body).status_code, 400, body)
        odd = {'object': 'whatsapp_business_account', 'entry': [1, {'changes': [
            None, {'field': 'messages', 'value': []},
            {'field': 'messages', 'value': {'messages': ['x']}}]}]}
        self.assertEqual(self._post(odd).status_code, 200)

    # 12 - disabled
    def test_disabled(self):
        self.config.is_active = False
        self.assertEqual(self._get('test-token-0123456789').status_code, 503)
        self.assertEqual(self._post(payload()).status_code, 503)
        self.assertFalse(self._leads('ABGGFlA5Fpa'))

    # Authentication of messages
    @mute_logger(CONTROLLER)
    def test_message_authentication(self):
        bad = {'X-Hub-Signature-256': 'sha256=' + '0' * 64}
        self.assertEqual(self._post(payload(), sign=False).status_code, 403)
        self.assertEqual(self._post(payload(), bad, sign=False).status_code, 403)
        self.assertEqual(
            self._post(payload(), {'X-Access-Token': 'wrong'}, sign=False).status_code, 403)
        self.config.app_secret = False
        self.assertEqual(self._post(payload()).status_code, 403)
        self.assertFalse(self._leads('ABGGFlA5Fpa'))
        for message_id, headers in (
                ('wamid.H1', {'X-Access-Token': 'test-token-0123456789'}),
                ('wamid.H2', {'Authorization': 'Bearer test-token-0123456789'})):
            response = self._post(payload({'id': message_id}), headers, sign=False)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(self._leads(message_id))

    @mute_logger(CONFIG)
    def test_one_failure_keeps_the_other_messages(self):
        Lead = type(self.env['crm.lead'])
        original = Lead._whatsapp_prepare_values

        def prepare(self, message, value):
            if message['id'] == 'wamid.BAD':
                raise ValueError('boom')
            return original(self, message, value)

        self.patch(Lead, '_whatsapp_prepare_values', prepare)
        message = {'from': '16315551181', 'type': 'text', 'text': {'body': 'hi'}}
        response = self._post(payload(messages=[
            dict(message, id='wamid.BAD'), dict(message, id='wamid.OK')]))
        self.assertEqual(response.status_code, 500)
        self.assertEqual(self._leads('wamid.BAD', 'wamid.OK').whatsapp_message_id, 'wamid.OK')

    def test_token_is_masked_in_the_log(self):
        record = logging.LogRecord('werkzeug', logging.INFO, '', 0, '"%s" %s',
                                   ('GET /x?hub.verify_token=s3cret&hub.challenge=1', 200), None)
        VerifyTokenLogFilter().filter(record)
        self.assertNotIn('s3cret', record.getMessage())
        self.assertIn('hub.challenge=1', record.getMessage())

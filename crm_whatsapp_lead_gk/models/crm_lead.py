import logging
from datetime import datetime, timezone

import psycopg2

from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import mute_logger, plaintext2html

_logger = logging.getLogger(__name__)

MEDIA_TYPES = ('image', 'document', 'audio', 'video', 'sticker')
MESSAGE_CONSTRAINT = 'crm_lead_whatsapp_message_id_uniq'


def _dict(value):
    return value if isinstance(value, dict) else {}


def _text(value):
    """Clean string out of a payload value (PostgreSQL refuses NUL)."""
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return ''
    return str(value).replace('\x00', '').strip()


class CrmLead(models.Model):
    _inherit = 'crm.lead'

    lead_source_type = fields.Selection(
        [('mail', 'Mail'), ('whatsapp', 'WhatsApp'),
         ('manual', 'Manual'), ('other', 'Other')],
        string='Lead Source Type', index=True, readonly=True, copy=False,
        default=lambda self: self._default_lead_source_type())
    whatsapp_message_id = fields.Char(
        string='WhatsApp Message ID', readonly=True, copy=False)
    whatsapp_number = fields.Char(
        string='WhatsApp Number', readonly=True, copy=False, index='btree_not_null')
    whatsapp_message_type = fields.Char(
        string='WhatsApp Message Type', readonly=True, copy=False)
    whatsapp_message_date = fields.Datetime(
        string='WhatsApp Message Date', readonly=True, copy=False)
    whatsapp_business_number = fields.Char(
        string='WhatsApp Business Number', readonly=True, copy=False)
    whatsapp_phone_number_id = fields.Char(
        string='WhatsApp Phone Number ID', readonly=True, copy=False)

    # The database has the last word: two simultaneous deliveries of the same
    # message cannot both get past this.
    _sql_constraints = [
        ('whatsapp_message_id_uniq', 'unique(whatsapp_message_id)',
         'A lead already exists for this WhatsApp message.'),
    ]

    @api.model
    def _default_lead_source_type(self):
        """Website forms, portals and scheduled jobs are not manual entry."""
        automated = self.env.uid == SUPERUSER_ID or self.env.user._is_public()
        return 'other' if automated else 'manual'

    # ------------------------------------------------------------------
    # Incoming message -> lead
    # ------------------------------------------------------------------
    @api.model
    def _whatsapp_create_lead(self, message, value):
        """Create the lead for one incoming message.

        :param dict message: one item of ``value.messages``
        :param dict value: the enclosing ``changes[].value``
        :return: the new lead, or an empty recordset when skipped
        """
        message_id = _text(message.get('id'))
        if not message_id:
            _logger.warning("WhatsApp webhook: message without an id ignored.")
            return self.browse()
        metadata = _dict(value.get('metadata'))
        business = _text(metadata.get('display_phone_number'))
        sender = _text(message.get('from'))
        if sender and sender.lstrip('+') == business.lstrip('+'):
            return self.browse()  # echo of a message the company sent
        if self.with_context(active_test=False).search_count(
                [('whatsapp_message_id', '=', message_id)], limit=1):
            _logger.info("WhatsApp webhook: message already processed.")
            return self.browse()

        values = self._whatsapp_prepare_values(message, value)
        try:
            # The failed INSERT would otherwise be logged with the message text.
            with mute_logger('odoo.sql_db'), self.env.cr.savepoint():
                lead = self.with_context(mail_create_nosubscribe=True).create(values)
        except psycopg2.errors.UniqueViolation as error:
            if error.diag.constraint_name != MESSAGE_CONSTRAINT:
                raise
            _logger.info("WhatsApp webhook: message processed by a parallel request.")
            return self.browse()
        if lead.whatsapp_message_type in MEDIA_TYPES:
            lead._whatsapp_process_media(_dict(message.get(lead.whatsapp_message_type)))
        return lead

    @api.model
    def _whatsapp_prepare_values(self, message, value):
        metadata = _dict(value.get('metadata'))
        contact = self._whatsapp_find_contact(message, value)
        number = (_text(message.get('from')) or _text(contact.get('wa_id'))).lstrip('+')
        customer = _text(_dict(contact.get('profile')).get('name'))
        message_type = _text(message.get('type')) or 'unknown'
        body = self._whatsapp_message_body(message, message_type)
        if not number:
            user_ref = _text(message.get('from_user_id')) or _text(contact.get('user_id'))
            if user_ref:
                body = '%s\n\n%s' % (body, _("WhatsApp user ID: %s", user_ref))

        # Same field mapping as Mail Leads, from an in-memory Mail Lead.
        values = self.env['crm.mail.lead'].new({
            'name': _("WhatsApp – %s", customer or number or _("Unknown")),
            'contact_name': customer,
            'body': plaintext2html(body.strip()),
            'company_id': self.env.company.id,
        })._prepare_crm_lead_values(self.env['res.users'])
        source = self.env.ref(
            'crm_whatsapp_lead_gk.utm_source_whatsapp', raise_if_not_found=False)
        tag = self.env.ref('crm_whatsapp_lead_gk.crm_tag_whatsapp', raise_if_not_found=False)
        values.update({
            'type': 'lead',
            'tag_ids': [fields.Command.set(tag.ids)] if tag else [],
            'phone': '+%s' % number if number else False,
            'source_id': source.id if source else False,
            'lead_source_type': 'whatsapp',
            'whatsapp_message_id': _text(message.get('id')),
            'whatsapp_number': number or False,
            'whatsapp_message_type': message_type,
            'whatsapp_message_date': self._whatsapp_parse_date(message.get('timestamp')),
            'whatsapp_business_number': _text(metadata.get('display_phone_number')) or False,
            'whatsapp_phone_number_id': _text(metadata.get('phone_number_id')) or False,
        })
        return values

    @api.model
    def _whatsapp_find_contact(self, message, value):
        """The contact block of this message's sender."""
        contacts = value.get('contacts')
        contacts = [c for c in contacts if isinstance(c, dict)] if isinstance(contacts, list) else []
        sender = _text(message.get('from'))
        user_ref = _text(message.get('from_user_id'))
        for contact in contacts:
            if ((sender and _text(contact.get('wa_id')) == sender)
                    or (user_ref and _text(contact.get('user_id')) == user_ref)):
                return contact
        return contacts[0] if len(contacts) == 1 else {}

    @api.model
    def _whatsapp_parse_date(self, timestamp):
        """Unix timestamp -> naive UTC, as Odoo stores datetimes."""
        try:
            return datetime.fromtimestamp(int(timestamp), timezone.utc).replace(tzinfo=None)
        except (TypeError, ValueError, OverflowError, OSError):
            return fields.Datetime.now()

    @api.model
    def _whatsapp_message_body(self, message, message_type):
        """Readable text of the message, whatever its type."""
        content = _dict(message.get(message_type))
        if message_type == 'text':
            return _text(content.get('body'))
        if message_type == 'button':
            return _text(content.get('text'))
        if message_type == 'interactive':
            reply = _dict(content.get(_text(content.get('type'))))
            if _text(reply.get('title')):
                return _text(reply.get('title'))
        lines = [_("WhatsApp message of type: %s", message_type)]
        if message_type in MEDIA_TYPES:
            for label, key in ((_("Caption"), 'caption'), (_("File"), 'filename'),
                               (_("Format"), 'mime_type'), (_("Media ID"), 'id')):
                if _text(content.get(key)):
                    lines.append('%s: %s' % (label, _text(content.get(key))))
        return '\n'.join(lines)

    def _whatsapp_process_media(self, media):
        """Extension point: download ``media['id']`` through the Graph API and
        attach it to the lead. Needs a Meta API access token, so nothing is
        fetched yet; the media details are kept in the description."""
        self.ensure_one()

    # ------------------------------------------------------------------
    # Assign To (same popup as Mail Leads)
    # ------------------------------------------------------------------
    def action_whatsapp_open_assign_wizard(self):
        pending = self.filtered(
            lambda lead: lead.lead_source_type == 'whatsapp' and not lead.user_id)
        if not pending:
            raise UserError(_("The selected WhatsApp lead(s) are already assigned."))
        return {
            'name': _("Assign to Salesperson"),
            'type': 'ir.actions.act_window',
            'res_model': 'crm.mail.lead.assign.wizard',
            'views': [(self.env.ref(
                'crm_whatsapp_lead_gk.whatsapp_assign_wizard_view_form').id, 'form')],
            'target': 'new',
            'context': {'default_whatsapp_lead_ids': [fields.Command.set(pending.ids)]},
        }

    def _whatsapp_assign_to_user(self, user):
        """Hand the lead(s) to a salesperson as opportunities, which is what
        assigning a Mail Lead does."""
        self.check_access('read')
        if any(lead.lead_source_type != 'whatsapp' for lead in self):
            raise UserError(_("Only WhatsApp leads can be assigned here."))
        already = self.filtered('user_id')
        if already:
            raise UserError(_("Already assigned: %s", ", ".join(already.mapped('name'))))
        # sudo: as in Mail Leads, a salesperson may not write a colleague's lead.
        for lead in self.sudo():
            lead.convert_opportunity(lead.partner_id, user_ids=user.ids)
            lead.message_post(
                body=_("WhatsApp lead assigned to %(user)s by %(actor)s.",
                       user=user.display_name, actor=self.env.user.display_name),
                subtype_xmlid='mail.mt_note')
        return True

from odoo import SUPERUSER_ID, api

# The former User level was removed in 18.0.1.2.0.
LEVELS = (('group_crm_mail_lead_admin', 'group_crm_whatsapp_admin'),)


def migrate(cr, version):
    """WhatsApp Leads used the Mail Leads access until 18.0.1.1.0. Give the
    people who had it the same level of the new access, once."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    for old, new in LEVELS:
        users = env.ref('crm_mail_lead_rk.' + old).with_context(active_test=False).users
        env.ref('crm_whatsapp_webhook_gk.' + new).write(
            {'users': [(4, user.id) for user in users]})

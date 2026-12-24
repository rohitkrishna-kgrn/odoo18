from odoo.addons.crm_whatsapp_lead_gk.hooks import adopt_whatsapp_tag


def migrate(cr, version):
    adopt_whatsapp_tag(cr)

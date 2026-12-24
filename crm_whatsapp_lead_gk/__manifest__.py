{
    'name': 'CRM WhatsApp Lead GK',
    'version': '18.0.1.4.0',
    'author': 'Gokul',
    'category': 'Sales/CRM',
    'summary': 'Turn incoming WhatsApp Business messages into CRM leads',
    'description': """
CRM WhatsApp Leads
==================

Receives WhatsApp messages from the Meta WhatsApp Cloud API and creates one
CRM lead per message, listed under CRM > WhatsApp Leads next to Mail Leads.
Set up under CRM > Configuration > WhatsApp Webhook Configuration.
""",
    'depends': ['crm', 'crm_mail_lead_rk', 'crm_extended_rk', 'utm'],
    'data': [
        'security/crm_whatsapp_security.xml',
        'security/ir.model.access.csv',
        'data/whatsapp_data.xml',
        'views/whatsapp_config_views.xml',
        'wizard/crm_mail_lead_assign_wizard_views.xml',
        'views/crm_lead_views.xml',
        'views/whatsapp_leads_menu.xml',
    ],
    'pre_init_hook': 'pre_init_hook',
    'post_init_hook': 'post_init_hook',
    'installable': True,
    'application': False,
    'license': 'LGPL-3',
}

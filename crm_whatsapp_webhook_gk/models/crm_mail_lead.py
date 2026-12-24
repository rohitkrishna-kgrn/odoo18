from odoo import models


class CrmMailLead(models.Model):
    _inherit = 'crm.mail.lead'

    def _prepare_crm_lead_values(self, user):
        values = super()._prepare_crm_lead_values(user)
        values['lead_source_type'] = 'mail'
        return values

from odoo import _, fields, models
from odoo.exceptions import UserError


class CrmMailLeadAssignWizard(models.TransientModel):
    _inherit = 'crm.mail.lead.assign.wizard'

    whatsapp_lead_ids = fields.Many2many(
        'crm.lead', 'crm_whatsapp_assign_wizard_lead_rel', 'wizard_id', 'lead_id',
        string='WhatsApp Leads')

    def action_assign(self):
        self.ensure_one()
        if not self.whatsapp_lead_ids:
            return super().action_assign()
        if not self.user_id:
            raise UserError(_("Please choose a salesperson."))
        leads = self.whatsapp_lead_ids
        leads._whatsapp_assign_to_user(self.user_id)
        action = self.env['ir.actions.actions']._for_xml_id(
            'crm_whatsapp_webhook_gk.whatsapp_lead_action')
        # The lead may now belong to a colleague and be out of this user's
        # reach, so go back to the list instead of opening it.
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'success',
                'title': _("Assigned"),
                'message': _("%(count)s WhatsApp lead(s) assigned to %(user)s.",
                             count=len(leads), user=self.user_id.display_name),
                'next': dict(action, target='main'),
            },
        }

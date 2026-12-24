import psycopg2
from lxml import etree

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged
from odoo.tools import mute_logger

from ..hooks import adopt_whatsapp_tag
from .common import payload


@tagged('post_install', '-at_install', 'crm_whatsapp')
class TestWhatsappLeads(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.config = cls.env['crm.whatsapp.config']._get_config()
        cls.salesman = new_test_user(cls.env, 'zqx_wa_sales', 'sales_team.group_sale_salesman')
        cls.wa_admin = new_test_user(cls.env, 'zqx_wa_admin', 'crm_whatsapp_lead_gk.group_crm_whatsapp_admin')
        cls.config._process_payload(payload())
        cls.lead = cls.env['crm.lead'].search([('whatsapp_message_id', '=', 'ABGGFlA5Fpa')])

    # 13 - configuration access
    def test_configuration_access(self):
        for user in (self.salesman,):
            with self.assertRaises(AccessError):
                self.config.with_user(user).read(['access_token'])
        config = self.config.with_user(self.wa_admin)
        old = config.access_token
        config.action_regenerate_token()
        self.assertNotEqual(config.access_token, old)
        self.assertTrue(config.webhook_url.endswith('/crm/whatsapp/webhook'))
        with self.assertRaises(AccessError):
            config.unlink()

    def test_weak_token_refused(self):
        for token in ('short', 'has a space in it 123'):
            with self.assertRaises(ValidationError):
                self.config.access_token = token

    def test_menus(self):
        leads = self.env.ref('crm_whatsapp_lead_gk.whatsapp_leads_menu')
        config = self.env.ref('crm_whatsapp_lead_gk.whatsapp_config_menu')
        visible = {user: self.env['ir.ui.menu'].with_user(user)._visible_menu_ids()
                   for user in (self.salesman, self.wa_admin)}
        self.assertNotIn(leads.id, visible[self.salesman])
        self.assertNotIn(config.id, visible[self.salesman])
        self.assertIn(leads.id, visible[self.wa_admin])
        self.assertIn(config.id, visible[self.wa_admin])

    def test_access_is_separate_from_mail_leads(self):
        leads = self.env.ref('crm_whatsapp_lead_gk.whatsapp_leads_menu')
        mail_leads = self.env.ref('crm_mail_lead_rk.crm_mail_lead_menu')
        mail_only = new_test_user(
            self.env, 'zqx_mail_only', 'crm_mail_lead_rk.group_crm_mail_lead_admin')
        Menu = self.env['ir.ui.menu']
        self.assertNotIn(leads.id, Menu.with_user(mail_only)._visible_menu_ids())
        self.assertNotIn(mail_leads.id, Menu.with_user(self.wa_admin)._visible_menu_ids())
        with self.assertRaises(AccessError):
            self.config.with_user(mail_only).read(['access_token'])

    def test_user_form_offers_administrator_only(self):
        category = self.env.ref('crm_whatsapp_lead_gk.module_category_crm_whatsapp')
        admin = self.env.ref('crm_whatsapp_lead_gk.group_crm_whatsapp_admin')
        self.assertEqual(self.env['res.groups'].search([('category_id', '=', category.id)]), admin)
        fields = self.env['res.users'].fields_get()
        self.assertTrue(f'in_group_{admin.id}' in fields or f'sel_groups_{admin.id}' in fields)

    def test_assigned_leads_visibility(self):
        self.lead._whatsapp_assign_to_user(self.salesman)
        Lead = self.env['crm.lead']
        domain = [('id', '=', self.lead.id)]
        self.assertTrue(Lead.with_user(self.wa_admin).search(domain))
        other = Lead.create({'name': 'Zqx', 'user_id': self.salesman.id})
        self.assertFalse(Lead.with_user(self.wa_admin).search([('id', '=', other.id)]))

    def test_assign_uses_the_mail_leads_popup(self):
        lead = self.lead.with_user(self.wa_admin)
        action = lead.action_whatsapp_open_assign_wizard()
        self.assertEqual(action['res_model'], 'crm.mail.lead.assign.wizard')
        wizard = self.env['crm.mail.lead.assign.wizard'].with_user(self.wa_admin).with_context(
            **action['context']).create({'user_id': self.salesman.id})
        self.assertEqual(wizard.whatsapp_lead_ids, lead)
        wizard.action_assign()
        self.assertEqual(self.lead.user_id, self.salesman)
        self.assertEqual(self.lead.type, 'opportunity')
        self.assertEqual(self.lead.stage_id, self.env.ref('crm.stage_lead1'))
        self.assertEqual(self.lead.lead_source_type, 'whatsapp')
        with self.assertRaises(UserError):
            self.lead.action_whatsapp_open_assign_wizard()

    def test_standard_conversion(self):
        self.lead.convert_opportunity(self.env['res.partner'], user_ids=self.salesman.ids)
        self.assertEqual(self.lead.type, 'opportunity')

    def test_mail_leads_still_work(self):
        server = self.env['crm.mail.server'].create({
            'name': 'Zqx mailbox', 'server': 'imap.example.com', 'user': 'zqx@example.com',
            'tag_id': self.env['crm.tag'].create({'name': 'Zqx mailbox tag'}).id})
        mail = self.env['crm.mail.lead'].create({
            'name': 'Zqx mail', 'server_id': server.id, 'message_id': '<zqx@wa.test>',
            'email_from': 'zqx@example.com', 'contact_name': 'Zqx', 'body': '<p>hello</p>'})
        wizard = self.env['crm.mail.lead.assign.wizard'].create({
            'mail_lead_ids': mail.ids, 'user_id': self.salesman.id})
        wizard.action_assign()
        self.assertEqual(mail.state, 'assigned')
        self.assertRecordValues(mail.lead_id, [{
            'name': 'Zqx mail', 'type': 'opportunity', 'user_id': self.salesman.id,
            'email_from': 'zqx@example.com', 'lead_source_type': 'mail'}])

    def test_source_type_of_other_leads(self):
        Lead = self.env['crm.lead']
        self.assertEqual(
            Lead.with_user(self.salesman).create({'name': 'Zqx'}).lead_source_type, 'manual')
        self.assertEqual(Lead.create({'name': 'Zqx'}).lead_source_type, 'other')
        self.assertFalse(self.lead.copy().whatsapp_message_id)

    @mute_logger('odoo.sql_db')
    def test_database_refuses_a_second_lead(self):
        with self.assertRaises(psycopg2.errors.UniqueViolation), self.env.cr.savepoint():
            self.env['crm.lead'].create({'name': 'Zqx', 'whatsapp_message_id': 'ABGGFlA5Fpa'})

    def test_email_is_mandatory_only_once_assigned(self):
        arch = etree.fromstring(self.env['crm.lead'].get_view(
            self.env.ref('crm.crm_lead_view_form').id, 'form')['arch'])
        rules = [node.get('required') for node in arch.iter('field')
                 if node.get('name') == 'email_from' and node.get('required')]
        self.assertEqual(rules, ["lead_source_type != 'whatsapp' or user_id"])

    def test_existing_tag_is_adopted(self):
        tag = self.env.ref('crm_whatsapp_lead_gk.crm_tag_whatsapp')
        self.env.flush_all()
        self.env.cr.execute("DELETE FROM ir_model_data WHERE name = 'crm_tag_whatsapp'")
        adopt_whatsapp_tag(self.env.cr)
        adopt_whatsapp_tag(self.env.cr)
        self.env.registry.clear_all_caches()
        self.assertEqual(self.env.ref('crm_whatsapp_lead_gk.crm_tag_whatsapp'), tag)

    def test_views_load(self):
        Lead = self.env['crm.lead'].with_user(self.wa_admin)
        ref = self.env.ref
        views = Lead.get_views([
            (ref('crm_whatsapp_lead_gk.whatsapp_lead_view_list').id, 'list'),
            (ref('crm_whatsapp_lead_gk.whatsapp_lead_view_search').id, 'search'),
            (ref('crm.crm_lead_view_form').id, 'form')])['views']
        self.assertIn('name="whatsapp"', views['form']['arch'])
        self.assertIn('action_whatsapp_open_assign_wizard', views['list']['arch'])

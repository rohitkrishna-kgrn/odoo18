from datetime import timedelta
from unittest.mock import patch

from lxml import etree

from odoo import fields
from odoo.addons.base.models.ir_mail_server import IrMailServer
from odoo.tests import TransactionCase, tagged

CRONS = (
    'cron_reminder_daily',
    'cron_upcoming_reminder_notification',
    'cron_due_today_reminder_notification',
)


@tagged('post_install', '-at_install')
class TestReminderDigest(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.today = fields.Date.today()
        cls.env['project.reminder.line'].search([]).unlink()
        cls.env['project.reminder.digest'].search([]).unlink()
        cls.pm1, cls.pm2 = cls.env['res.users'].with_context(no_reset_password=True).create([{
            'name': name, 'login': login, 'email': login, 'is_dedicated_manager': True,
        } for name, login in (('Manager One', 'pm1@example.com'), ('Manager Two', 'pm2@example.com'))])
        cls.product = cls.env['product.product'].create({'name': 'Audit', 'type': 'service'})

    def _line(self, manager, days, customer='Customer', project_customer=True, state='scheduled'):
        partner = self.env['res.partner'].create({'name': customer})
        order = self.env['sale.order'].with_context(tracking_disable=True).create({
            'partner_id': partner.id,
            'new_renewed': 'renewed',  # new quotations need a CRM pipeline and a sales team
            'order_line': [(0, 0, {
                'product_id': self.product.id, 'manager_id': manager.id,
                'deadline': self.today, 'estimated_hours': 1,
                'engagement_start': self.today, 'engagement_end': self.today + timedelta(days=365),
            })],
        })
        project = self.env['project.project'].create({
            'name': 'Project of %s' % customer, 'user_id': manager.id,
            'partner_id': partner.id if project_customer else False,
        })
        schedule = self.env['project.reminder.schedule'].create({
            'project_id': project.id, 'reminder_type': 'monthly',
            'sale_order_line_id': order.order_line[0].id, 'state': 'scheduled',
        })
        line = self.env['project.reminder.line'].create({
            'schedule_id': schedule.id, 'state': state,
            'reminder_date': self.today + timedelta(days=days),
        })
        # create() derives the state from the date; put back what is tested
        line.state = state
        return line

    def _run(self, crons=CRONS, refuse=()):
        """Run the real scheduled actions; returns [(to, subject, attachments)]."""
        sent = []

        def send_email(server, message, *args, **kwargs):
            if message['To'] in refuse:
                raise OSError('refused')
            sent.append((message['To'], message['Subject'], [
                (part.get_filename(), part.get_content_type())
                for part in message.iter_attachments()]))
            return message['Message-Id']

        with patch.object(IrMailServer, 'connect', lambda *a, **k: None), \
                patch.object(IrMailServer, 'send_email', send_email):
            for name in crons:
                self.env.ref('project_reminder_gk.%s' % name).ir_actions_server_id.run()
        return sent

    def _digest(self, manager, report_type):
        return self.env['project.reminder.digest'].search([
            ('email', '=', manager.email), ('report_type', '=', report_type)])

    def _html(self, digest):
        return self.env['ir.actions.report']._render_qweb_html(
            'project_reminder_gk.report_project_reminder_digest', digest.ids)[0].decode()

    def test_one_email_per_action_and_manager(self):
        due = self._line(self.pm1, 0, 'Alpha Trading', state='upcoming') \
            | self._line(self.pm1, 0, 'Beta Foods', state='upcoming')
        upcoming = self._line(self.pm1, 2, 'Gamma Steel')
        done = self._line(self.pm1, -1, 'Delta Marine', state='notification_sent')
        other = self._line(self.pm2, 2, 'Epsilon Group', state='upcoming')
        later = self._line(self.pm1, 10, 'Zeta Later')

        date = self.today.strftime('%d %b %Y')
        expected = {
            'cron_reminder_daily': (
                'Daily Status Update', ['pm1@example.com'], ['Gamma Steel', 'Delta Marine']),
            'cron_upcoming_reminder_notification': (
                'Upcoming Reminder Notification', ['pm1@example.com', 'pm2@example.com'],
                ['Gamma Steel']),
            'cron_due_today_reminder_notification': (
                'Due Today Reminder Notification', ['pm1@example.com'],
                ['Alpha Trading', 'Beta Foods']),
        }
        customers = {'Alpha Trading', 'Beta Foods', 'Gamma Steel', 'Delta Marine',
                     'Epsilon Group', 'Zeta Later'}
        for (cron, (title, addresses, listed)), report_type in zip(
                expected.items(), ('status', 'upcoming', 'due')):
            sent = self._run([cron])
            self.assertEqual(sorted(m[0] for m in sent), addresses)
            for _to, subject, attachments in sent:
                self.assertEqual(subject, 'Project Reminders: %s - %s' % (title, date))
                self.assertEqual(len(attachments), 1)
                self.assertTrue(attachments[0][0].endswith('.pdf'))
            html = self._html(self._digest(self.pm1, report_type))
            for name in customers:  # the Customer cell
                (self.assertIn if name in listed else self.assertNotIn)('>%s<' % name, html)

        self.assertEqual(set(due.mapped('state')), {'notification_sent'})
        self.assertTrue(all(due.mapped('due_today_mail_sent')))
        self.assertTrue(upcoming.upcoming_mail_sent)
        self.assertEqual(upcoming.state, 'upcoming')
        self.assertEqual(done.state, 'completed')
        self.assertEqual(done.schedule_id.state, 'completed')
        self.assertTrue(other.upcoming_mail_sent)
        self.assertEqual(later.state, 'scheduled')

    def test_reruns_send_nothing_more(self):
        self._line(self.pm1, 0)
        self._line(self.pm1, 2)
        self.assertEqual(len(self._run()), 3)
        self.assertFalse(self._run())
        # Something added after today's email waits for tomorrow's
        late = self._line(self.pm1, 2)
        self.assertFalse(self._run(CRONS[1:]))
        self.assertFalse(late.upcoming_mail_sent)

    def test_nothing_to_report_sends_nothing(self):
        self._line(self.pm1, 10)
        self.assertFalse(self._run())

    def test_customer_falls_back_to_the_sale_order(self):
        line = self._line(self.pm1, 0, 'Order Customer', project_customer=False)
        line.project_id.partner_id = False
        self._run(CRONS[2:])
        self.assertIn('>Order Customer<', self._html(self._digest(self.pm1, 'due')))

    def test_refused_email_is_retried_not_duplicated(self):
        line1, line2 = self._line(self.pm1, 0), self._line(self.pm2, 0)
        sent = self._run(CRONS[2:], refuse=('pm1@example.com',))
        self.assertEqual([m[0] for m in sent], ['pm2@example.com'])
        self.assertFalse(line1.due_today_mail_sent)
        self.assertEqual(line1.state, 'scheduled')
        self.assertEqual(line2.state, 'notification_sent')
        self.assertEqual([m[0] for m in self._run(CRONS[2:])], ['pm1@example.com'])
        self.assertTrue(line1.due_today_mail_sent)
        self.assertEqual(len(self._digest(self.pm1, 'due')), 1)

    def test_shared_mailbox_and_missing_email(self):
        self.pm2.email = 'PM1@example.com'
        nobody = self.env['res.users'].with_context(no_reset_password=True).create(
            {'name': 'No Mail', 'login': 'nomail', 'is_dedicated_manager': True})
        self._line(self.pm1, 0)
        self._line(self.pm2, 0)
        skipped = self._line(nobody, 0)
        self.assertEqual([m[0] for m in self._run(CRONS[2:])], ['pm1@example.com'])
        self.assertFalse(skipped.due_today_mail_sent)

    def test_lines_cannot_be_created_without_a_schedule_from_the_screen(self):
        for view_type in ('list', 'form', 'calendar'):
            arch = self.env['project.reminder.line'].get_view(view_type=view_type)['arch']
            self.assertEqual(etree.fromstring(arch).get('create'), '0', view_type)

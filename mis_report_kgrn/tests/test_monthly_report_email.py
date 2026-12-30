"""One email per scheduled action: see models/mis_monthly_report_email.py."""

from unittest.mock import patch

from dateutil.relativedelta import relativedelta

from odoo import fields
from odoo.tests import TransactionCase, tagged

PERIOD = fields.Date.to_date('2031-03-01')


@tagged('post_install', '-at_install')
class TestMonthlyReportEmail(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Email = cls.env['mis.monthly.report.email']
        cls.groups = {name: cls.env.ref(f'mis_report_kgrn.group_mis_{name}')
                      for name in ('scorecard_recipient', 'hr', 'admin')}
        for group in cls.groups.values():
            group.sudo().users = [(5, 0, 0)]
        # `both` is configured for both reports, `head` only for the scorecard
        # and `admin` only for the warning counter.
        cls.both = cls._user('both', 'hr')
        cls.head = cls._user('head', 'scorecard_recipient')
        cls.admin = cls._user('admin', 'admin')

    @classmethod
    def _user(cls, name, group):
        return cls.env['res.users'].with_context(no_reset_password=True).create({
            'name': f'MRE {name}', 'login': f'mre_{name}', 'email': f'mre_{name}@example.com',
            'groups_id': [(4, cls.env.ref('base.group_user').id), (4, cls.groups[group].id)],
        })

    def _scorecard(self):
        log, rows = self.env['mis.performance.report.log']._generate_scorecard(PERIOD)
        record = self.Email._store_report('scorecard', PERIOD, rows, log)
        record._send_report()
        return record

    def _warnings(self):
        rows = self.env['mis.warning.notice']._counter_rows(PERIOD)
        record = self.Email._store_report('warning', PERIOD, rows)
        record._send_report()
        return record

    def _addresses(self, record):
        return sorted(record.mail_ids.filtered(lambda m: m.state != 'cancel').mapped('email_to'))

    def test_scorecard_is_sent_alone(self):
        record = self._scorecard()
        self.assertEqual(self._addresses(record), ['mre_both@example.com', 'mre_head@example.com'])
        self.assertEqual(record.state, 'sent')
        self.assertTrue(record.scorecard_log_id.email_sent)
        self.assertFalse(self.Email.search([
            ('period_date', '=', PERIOD), ('report_type', '=', 'warning')]))
        for mail in record.mail_ids:
            self.assertIn('Performance Scorecard', mail.subject)
            self.assertEqual(sorted(mail.attachment_ids.mapped('name')), [
                'Performance_Scorecard_2031_03.pdf', 'Performance_Scorecard_2031_03.xlsx'])

    def test_warnings_are_sent_alone(self):
        record = self._warnings()
        self.assertEqual(self._addresses(record), ['mre_admin@example.com', 'mre_both@example.com'])
        self.assertEqual(record.state, 'sent')
        for mail in record.mail_ids:
            self.assertIn('Warning Notice Counter', mail.subject)
            self.assertEqual(mail.attachment_ids.mapped('name'),
                             ['Warning_Notice_Counter_2031_03.pdf'])

    def test_recipient_of_both_gets_two_separate_emails(self):
        scorecard, warnings = self._scorecard(), self._warnings()
        self.assertNotEqual(scorecard, warnings)
        self.assertFalse(scorecard.mail_ids & warnings.mail_ids)
        both = (scorecard.mail_ids | warnings.mail_ids).filtered(
            lambda m: m.email_to == 'mre_both@example.com')
        self.assertEqual(len(both), 2)

    def test_pdfs_carry_the_logo(self):
        Report = self.env['ir.actions.report']
        for record, report in ((self._scorecard(), 'report_mis_monthly_scorecard'),
                               (self._warnings(), 'report_mis_monthly_warnings')):
            html = Report._render_qweb_html(f'mis_report_kgrn.{report}', record.ids)[0].decode()
            self.assertIn(record._logo_data_uri(), html)

    def test_rerun_does_not_send_again(self):
        for run in (self._scorecard, self._warnings):
            run()
            self.assertEqual(len(run().mail_ids), 2)

    def test_same_address_on_two_users_gets_one_email(self):
        self.head.email = 'MRE_both@Example.com'
        self.assertEqual(self._addresses(self._scorecard()), ['mre_both@example.com'])

    def test_only_failed_recipients_are_retried(self):
        real_send = type(self.env['ir.mail_server']).send_email

        def fail_for_head(server, message, *args, **kwargs):
            if 'mre_head' in message['To']:
                raise OSError('mailbox unavailable')
            return real_send(server, message, *args, **kwargs)

        with patch.object(type(self.env['ir.mail_server']), 'send_email', fail_for_head):
            record = self._scorecard()
        self.assertEqual(record.state, 'failed')
        record.action_send()
        self.assertEqual(len(record.mail_ids), 3, "Only the failed one is sent again")
        self.assertEqual(self._addresses(record), ['mre_both@example.com', 'mre_head@example.com'])
        self.assertEqual(record.state, 'sent')

    def test_crons_send_their_own_report(self):
        """The real scheduled-action methods, one email type each."""
        period = fields.Date.context_today(self.Email).replace(day=1) - relativedelta(months=1)
        own = lambda: {r.report_type: r for r in self.Email.search([('period_date', '=', period)])}
        self.Email.search([('period_date', '=', period)]).unlink()
        self.env['mis.performance.report.log']._cron_generate_monthly_scorecard()
        self.assertEqual(list(own()), ['scorecard'])
        self.env['mis.warning.notice']._cron_run_escalation()
        self.assertEqual(sorted(own()), ['scorecard', 'warning'])
        for record in own().values():
            self.assertEqual(record.state, 'sent')

    def test_escalation_does_not_email_hr(self):
        """The To-Do stays; Odoo's own "assigned to you" email does not."""
        employee = self.env['hr.employee'].create({'name': 'MRE Auditor'})
        case = self.env['mis.warning.notice'].create({
            'employee_id': employee.id, 'employee_name': employee.name, 'period_date': PERIOD})
        before = self.env['mail.mail'].search_count([])
        case._advance_to_flag()
        self.assertEqual(len(case.activity_ids), 2)
        self.assertEqual(self.env['mail.mail'].search_count([]), before)

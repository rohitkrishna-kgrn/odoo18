"""One daily deadline email per person from each deadline scheduled action.

    Project Extended: Project Deadline Alerts -> one email + PDF of projects
    Project Extended: Task Deadline Alerts    -> one email + PDF of tasks

The two are independent: somebody with both kinds of deadline on a day gets two
emails, somebody with one kind gets one. Which records are owed an alert, and
to whom, is decided in ``deadline.alert.mixin``: this file only groups and
delivers.
"""

import base64
import logging
import threading
from contextlib import contextmanager

import pytz

from odoo import _, api, fields, models
from odoo.tools import email_normalize

from .engagement_tracking import _extract_se_code

_logger = logging.getLogger(__name__)

# model -> (report type, records field on the recipient)
SOURCES = {
    'project.project': ('project', 'project_ids'),
    'project.task': ('task', 'task_ids'),
}

REPORT_NAME = 'project_extended_rk.report_deadline_alert_digest'
TEMPLATE_XMLID = 'project_extended_rk.mail_template_deadline_alert_digest'


def _is_testing():
    return getattr(threading.current_thread(), 'testing', False)


class DeadlineAlertDigest(models.Model):
    _name = 'deadline.alert.digest'
    _description = 'Daily Deadline Alert Report'
    _order = 'date desc, report_type'
    _rec_name = 'date'

    date = fields.Date(required=True, readonly=True)
    report_type = fields.Selection([
        ('project', 'Project Deadline Alerts'),
        ('task', 'Task Deadline Alerts'),
    ], string='Report', required=True, readonly=True)
    recipient_ids = fields.One2many('deadline.alert.digest.recipient', 'digest_id',
                                    string='Recipients', readonly=True)

    _sql_constraints = [
        ('date_type_unique', 'unique(date, report_type)',
         'There is already a report of this kind for this day.'),
    ]

    @api.model
    def _send_daily_report(self, records):
        """Email today's report about these records, once per day."""
        report_type = SOURCES[records._name][0]
        today = fields.Date.context_today(self)
        with self._exclusive_run():
            digest = self.sudo().search(
                [('date', '=', today), ('report_type', '=', report_type)])
            if digest:
                # Re-run on the same day: never a second email, only another
                # attempt at the ones the mail server refused. Anything newly
                # owed stays unstamped, for the next day's run.
                _logger.info("Deadline report %s (%s) was already created.", today, report_type)
                digest._send_mails(retry=True)
            elif records:
                digest = self.sudo().create({'date': today, 'report_type': report_type})
                digest._create_mails(records.sudo())
                # Saved before anything is sent: an email that has left must
                # never be forgotten, or it would go out twice.
                self._commit()
                digest._send_mails()
            return digest

    @contextmanager
    def _exclusive_run(self):
        """One run at a time, so a scheduled action started by hand while it is
        already running cannot email somebody twice.

        The lock is held by the session so it survives the commits; the commit
        right after taking it gives this run a view of what the other saved."""
        if _is_testing():
            yield
            return
        cr = self.env.cr
        cr.execute("SELECT pg_advisory_lock(hashtext(%s))", [self._name])
        try:
            self._commit()
            yield
            self._commit()
        except BaseException:
            cr.rollback()
            raise
        finally:
            cr.execute("SELECT pg_advisory_unlock(hashtext(%s))", [self._name])

    def _commit(self):
        if not _is_testing():
            self.env.cr.commit()
            self.env.invalidate_all()

    def _create_mails(self, records):
        """Group the records per recipient and queue one email each."""
        self.ensure_one()
        records_field = SOURCES[records._name][1]
        # Re-checked now that this run holds the lock.
        records = records.filtered(lambda r: r._deadline_alert_kind(self.date))
        followers = records._deadline_alert_followers()
        # One entry per address, so two accounts sharing a mailbox get one email.
        per_address = {}
        for record in records:
            users = record._deadline_alert_recipients() | followers[record.id]
            for user in users:
                address = email_normalize(user.email)
                if not address:
                    _logger.warning("Deadline report %s: %s has no valid email address.",
                                    self.date, user.login)
                    continue
                per_address.setdefault(address, (user, []))[1].append(record.id)
            record._deadline_alert_mark_done(self.date, users)

        recipients = self.env['deadline.alert.digest.recipient'].create([{
            'digest_id': self.id,
            'user_id': user.id,
            'email': address,
            records_field: [(6, 0, ids)],
        } for address, (user, ids) in per_address.items()])
        for recipient in recipients:
            recipient._create_mail()
        _logger.info("Deadline report %s (%s): %s record(s), %s recipient(s).",
                     self.date, self.report_type, len(records), len(recipients))

    def _send_mails(self, retry=False):
        self.ensure_one()
        mails = self.recipient_ids.mail_id
        if retry:
            mails.filtered(lambda m: m.state == 'exception').write({'state': 'outgoing'})
        mails = mails.filtered(lambda m: m.state == 'outgoing')
        if not mails:
            return
        mails.send(auto_commit=not _is_testing())
        failed = mails.filtered(lambda m: m.state == 'exception')
        if failed:
            _logger.warning("Deadline report %s: %s of %s email(s) not delivered: %s",
                            self.date, len(failed), len(mails), failed[0].failure_reason or '')


class DeadlineAlertDigestRecipient(models.Model):
    _name = 'deadline.alert.digest.recipient'
    _description = 'Daily Deadline Alert Report Recipient'
    _order = 'digest_id desc, email'
    _rec_name = 'email'

    digest_id = fields.Many2one('deadline.alert.digest', required=True, readonly=True,
                                ondelete='cascade', index=True)
    date = fields.Date(related='digest_id.date')
    report_type = fields.Selection(related='digest_id.report_type')
    user_id = fields.Many2one('res.users', string='User', required=True, readonly=True,
                              ondelete='cascade')
    email = fields.Char(required=True, readonly=True)
    # Only the one matching the report type is filled.
    project_ids = fields.Many2many('project.project', string='Projects', readonly=True)
    task_ids = fields.Many2many('project.task', string='Tasks', readonly=True)
    record_count = fields.Integer(string='Records Listed', compute='_compute_record_count')
    mail_id = fields.Many2one('mail.mail', string='Email', readonly=True, ondelete='set null')
    mail_state = fields.Selection(related='mail_id.state', string='Email Status')
    report_pdf = fields.Binary(string='PDF', readonly=True, attachment=True)
    report_pdf_name = fields.Char(readonly=True)

    _sql_constraints = [
        ('email_unique', 'unique(digest_id, email)',
         'This address already has an email for this report.'),
    ]

    @api.depends('project_ids', 'task_ids')
    def _compute_record_count(self):
        for rec in self:
            rec.record_count = len(rec.project_ids) + len(rec.task_ids)

    def _create_mail(self):
        """Render this recipient's PDF and queue the email carrying it."""
        self.ensure_one()
        pdf = self.env['ir.actions.report']._render_qweb_pdf(REPORT_NAME, self.ids)[0]
        self.write({
            'report_pdf': base64.b64encode(pdf),
            'report_pdf_name': '%s_Deadline_Alerts_%s.pdf' % (
                self.report_type.capitalize(), self.date.strftime('%Y_%m_%d')),
        })
        attachment = self.env['ir.attachment'].create({
            'name': self.report_pdf_name,
            'datas': self.report_pdf,
            'res_model': self._name,
            'res_id': self.id,
            'mimetype': 'application/pdf',
        })
        self.mail_id = self.env.ref(TEMPLATE_XMLID).send_mail(
            self.id, force_send=False, email_values={
                'email_to': self.email,
                'attachment_ids': [(6, 0, attachment.ids)],
            })

    # ------------------------------------------------------------------
    # PDF content
    # ------------------------------------------------------------------

    def _generated_on(self):
        """When the report was made, on the recipient's clock."""
        tz = pytz.timezone(self.user_id.tz or 'Asia/Dubai')
        return pytz.utc.localize(fields.Datetime.now()).astimezone(tz).strftime('%d %b %Y, %H:%M')

    def _report_rows(self):
        """The table rows, nearest deadline first."""
        self.ensure_one()
        # active_test: a deactivated assignee must still be named.
        records = self.task_ids if self.report_type == 'task' else self.project_ids
        records = records.with_context(active_test=False)
        return [self._report_row(record) for record in records.sorted(lambda r: (
            r._deadline_alert_date(),
            (r.project_id if r._name == 'project.task' else r).name or '',
            r.name or '',
        ))]

    def _report_row(self, record):
        is_task = record._name == 'project.task'
        project = record.project_id if is_task else record
        order = project.engagement_order_id or project.sale_order_id
        if is_task:
            order = record.sale_line_id.order_id or record.sale_order_id or order
        customer = record.partner_id or project.partner_id or order.partner_id
        deadline = record._deadline_alert_date()
        days = (deadline - self.date).days
        if days > 0:
            remaining = _("%s day(s) left", days)
        elif days == 0:
            remaining = _("Due today")
        else:
            remaining = _("%s day(s) overdue", -days)
        return {
            'project': project.name or '—',
            'se_number': order.name or _extract_se_code(project.name) or '—',
            'customer': customer.display_name or '—',
            'manager': project.user_id.name or _("Not set"),
            'department': project.department_id.name or '—',
            'task': record.name if is_task else '',
            'assignees': ', '.join(record.user_ids.mapped('name')) or _("Unassigned") if is_task else '',
            'deadline': deadline.strftime('%d %b %Y'),
            'status': record.stage_id.name or _("Not set"),
            'remaining': remaining,
            'css': 'dl_red' if days <= 0 else 'dl_amber' if days <= 2 else '',
        }

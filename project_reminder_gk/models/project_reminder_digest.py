"""One email a day per Project Manager from each daily scheduled action.

    Daily Status Update            -> reminders whose status changed today
    Upcoming Reminder Notification -> reminders due within the next 2 days
    Due Today Reminder Notification -> reminders due today

Each email carries one PDF listing all of the manager's projects. Every action
also retries the emails the mail server refused earlier that day.
"""

import base64
import logging
import threading
from contextlib import contextmanager
from datetime import timedelta

import pytz

from odoo import _, api, fields, models
from odoo.tools import email_normalize

_logger = logging.getLogger(__name__)

# How many days before the reminder date the upcoming reminder goes out.
UPCOMING_LEAD_DAYS = 2

REPORT_NAME = 'project_reminder_gk.report_project_reminder_digest'
TEMPLATE_XMLID = 'project_reminder_gk.mail_template_project_reminder_digest'


def _is_testing():
    return getattr(threading.current_thread(), 'testing', False)


class ProjectReminderDigest(models.Model):
    _name = 'project.reminder.digest'
    _description = 'Daily Project Reminder Email'
    _order = 'date desc, email'
    _rec_name = 'email'

    date = fields.Date(required=True, readonly=True, index=True)
    report_type = fields.Selection([
        ('status', 'Daily Status Update'),
        ('upcoming', 'Upcoming Reminder Notification'),
        ('due', 'Due Today Reminder Notification'),
    ], string='Scheduled Action', required=True, readonly=True)
    user_id = fields.Many2one('res.users', string='Project Manager', required=True,
                              readonly=True, ondelete='cascade')
    email = fields.Char(required=True, readonly=True)
    line_ids = fields.Many2many('project.reminder.line', string='Reminders', readonly=True)
    line_count = fields.Integer(string='Reminders Listed', compute='_compute_line_count')
    mail_id = fields.Many2one('mail.mail', string='Email Message', readonly=True,
                              ondelete='set null')
    mail_state = fields.Selection(related='mail_id.state', string='Email Status')
    is_sent = fields.Boolean(string='Sent', readonly=True,
                             help='The email left and its reminders were marked as notified.')
    report_pdf = fields.Binary(string='PDF', readonly=True, attachment=True)
    report_pdf_name = fields.Char(readonly=True)

    _sql_constraints = [
        ('date_type_email_unique', 'unique(date, report_type, email)',
         'This address already has this reminder email for this day.'),
    ]

    @api.depends('line_ids')
    def _compute_line_count(self):
        for rec in self:
            rec.line_count = len(rec.line_ids)

    # ── Sending ──────────────────────────────────────────────────────────────

    @api.model
    def _run_action(self, report_type):
        """Send today's emails of one scheduled action."""
        with self._exclusive_run():
            self._create_digests(report_type, self._owed_lines(report_type))
            self.search([('is_sent', '=', False)])._deliver()

    @api.model
    def _owed_lines(self, report_type):
        """The reminder lines this action has to report today."""
        if report_type == 'status':
            return self.env['project.reminder.schedule']._update_statuses()
        today = fields.Date.today()
        domain = [('state', 'in', ['scheduled', 'upcoming'])]
        if report_type == 'due':
            domain += [('reminder_date', '=', today), ('due_today_mail_sent', '=', False)]
        else:
            # A window, not one exact day, so a reminder missed yesterday (server
            # down, mail refused, added late) is still announced before it is due.
            domain += [('reminder_date', '>', today),
                       ('reminder_date', '<=', today + timedelta(days=UPCOMING_LEAD_DAYS)),
                       ('upcoming_mail_sent', '=', False)]
        return self.env['project.reminder.line'].search(domain)

    @contextmanager
    def _exclusive_run(self):
        """One run at a time: after downtime the three actions can fire together.

        The lock belongs to the session, so it survives the commits. The commit
        right after taking it lets this run see what the previous one saved.
        """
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

    @api.model
    def _create_digests(self, report_type, lines):
        """Queue one email per Project Manager address about these lines."""
        today = fields.Date.today()
        already = set(self.search([
            ('date', '=', today), ('report_type', '=', report_type)]).mapped('email'))
        per_address = {}
        for line in lines:
            manager = line.project_manager_id
            address = email_normalize(manager.email)
            if not address:
                _logger.warning('Project reminders: line %s has no project manager '
                                'email, skipped.', line.id)
            elif address not in already:
                per_address.setdefault(address, (manager, []))[1].append(line.id)

        digests = self.browse()
        for address, (manager, line_ids) in per_address.items():
            try:
                with self.env.cr.savepoint():
                    digest = self.create({
                        'date': today,
                        'report_type': report_type,
                        'email': address,
                        'user_id': manager.id,
                        'line_ids': [(6, 0, line_ids)],
                    })
                    digest._create_mail()
                    digests |= digest
            except Exception:
                # Nobody else's email may be lost.
                _logger.exception('Project reminders: could not prepare the email to %s',
                                  address)
        _logger.info('Project reminders %s (%s): %d line(s), %d new email(s).',
                     today, report_type, len(lines), len(digests))
        return digests

    def _title(self):
        self.ensure_one()
        return dict(self._fields['report_type']._description_selection(self.env))[self.report_type]

    def _create_mail(self):
        """Render the PDF and queue the email carrying it."""
        self.ensure_one()
        pdf = self.env['ir.actions.report']._render_qweb_pdf(REPORT_NAME, self.ids)[0]
        self.write({
            'report_pdf': base64.b64encode(pdf),
            'report_pdf_name': '%s_%s.pdf' % (
                self._title().replace(' ', '_'), self.date.strftime('%Y_%m_%d')),
        })
        attachment = self.env['ir.attachment'].create({
            'name': self.report_pdf_name,
            'raw': pdf,
            'res_model': self._name,
            'res_id': self.id,
            'mimetype': 'application/pdf',
        })
        self.mail_id = self.env.ref(TEMPLATE_XMLID).send_mail(
            self.id, force_send=False, email_values={
                'email_to': self.email,
                'attachment_ids': [(6, 0, attachment.ids)],
            })

    def _deliver(self):
        """Send what is queued, then mark the reminders of every email that left."""
        # Saved before anything is sent: an email that has left must never be
        # forgotten, or it would go out twice.
        self._commit()
        today = fields.Date.today()
        # Older refused emails stay as they are: their reminders are either
        # listed again in a newer email or already past.
        mails = self.filtered(lambda d: d.date == today).mail_id
        mails.filtered(lambda m: m.state == 'exception').write({'state': 'outgoing'})
        mails = mails.filtered(lambda m: m.state == 'outgoing')
        if mails:
            mails.send(auto_commit=not _is_testing())
        failed = mails.filtered(lambda m: m.state == 'exception')
        if failed:
            _logger.warning('Project reminders: %d of %d email(s) not delivered: %s',
                            len(failed), len(mails), failed[0].failure_reason or '')
        for digest in self.filtered(lambda d: d.mail_id.state == 'sent'):
            digest._mark_sent()
        self._commit()

    def _mark_sent(self):
        self.ensure_one()
        self.is_sent = True
        if self.report_type == 'status':
            return
        if self.report_type == 'upcoming':
            self.line_ids.write({'upcoming_mail_sent': True})
        else:
            self.line_ids.write({'due_today_mail_sent': True})
            self.line_ids.filtered(
                lambda l: l.state in ('scheduled', 'upcoming')).write({'state': 'notification_sent'})
            self.line_ids.schedule_id._refresh_state_from_lines()
        for line in self.line_ids:
            # Logged, not posted: a post could email the followers as well.
            line.schedule_id._message_log(body=_(
                "Reminder for %(date)s included in the %(report)s email to %(manager)s.",
                report=self._title(), date=line.reminder_date.strftime('%d-%b-%Y'), manager=self.user_id.name))

    # ── PDF content ──────────────────────────────────────────────────────────

    def _generated_on(self):
        """When the report was made, on the recipient's clock."""
        tz = pytz.timezone(self.user_id.tz or 'Asia/Dubai')
        return pytz.utc.localize(fields.Datetime.now()).astimezone(tz).strftime('%d %b %Y, %H:%M')

    def _report_sections(self):
        self.ensure_one()
        lines = self.line_ids
        if self.report_type == 'status':
            completed = lines.filtered(lambda l: l.reminder_date < self.date)
            sections = [
                (_("Moved to Upcoming"), 'amber', lines - completed),
                (_("Marked Completed (reminder date passed)"), 'green', completed),
            ]
        elif self.report_type == 'upcoming':
            sections = [(_("Upcoming Reminders"), 'amber', lines)]
        else:
            sections = [(_("Due Today"), 'red', lines)]
        return [{
            'title': title,
            'css': css,
            'rows': [self._report_row(line) for line in lines.sorted(
                lambda l: (l.reminder_date, l.project_id.name or '', l.id))],
        } for title, css, lines in sections if lines]

    def _report_row(self, line):
        order = line.sale_order_id or line.project_id.sale_order_id
        customer = line.customer_id or line.project_id.partner_id or order.partner_id
        days = (line.reminder_date - self.date).days
        if days > 0:
            status = _("In %s day(s)", days)
        elif days == 0:
            status = _("Due today")
        else:
            status = _("Completed")
        types = dict(line._fields['reminder_type']._description_selection(self.env))
        return {
            'project': line.project_id.name or '—',
            'customer': customer.display_name or '—',
            'order': order.name or '—',
            'type': types.get(line.reminder_type, '—'),
            'period': line.period_label or '—',
            'date': line.reminder_date.strftime('%d %b %Y'),
            'status': status,
            'remarks': line.remarks or '',
        }

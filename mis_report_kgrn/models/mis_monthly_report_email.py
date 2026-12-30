"""The monthly MIS report emails, one record per report and month.

Each scheduled action sends its own email, independently of the other:

    MIS: Generate Monthly Performance Scorecard  -> Excel + PDF
    MIS: Performance Warning Notice Counter      -> PDF only

The action stores what it produced here, then calls :meth:`_send_report`.
A recipient whose email went out is never emailed that report again for the
same month, so either action can be re-run by hand: only failed or newly
added recipients are attempted.
"""

import base64
import logging
import threading
from contextlib import contextmanager

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import email_normalize, file_open

_logger = logging.getLogger(__name__)

XLSX_MIMETYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'

# Mails in these states are delivered or about to be: never send another.
HANDLED_MAIL_STATES = ('sent', 'received', 'outgoing')

# report type: (mail template, PDF report, file name)
REPORTS = {
    'scorecard': ('mis_report_kgrn.mail_template_mis_monthly_scorecard',
                  'mis_report_kgrn.report_mis_monthly_scorecard',
                  'Performance_Scorecard'),
    'warning': ('mis_report_kgrn.mail_template_mis_monthly_warnings',
                'mis_report_kgrn.report_mis_monthly_warnings',
                'Warning_Notice_Counter'),
}


def _is_testing():
    return getattr(threading.current_thread(), 'testing', False)


class MisMonthlyReportEmail(models.Model):
    _name = 'mis.monthly.report.email'
    _description = 'MIS Monthly Report Email'
    _order = 'period_date desc, report_type'
    _rec_name = 'period_label'

    period_date = fields.Date(string='Period', required=True, readonly=True)
    period_label = fields.Char(string='Month', required=True, readonly=True)

    report_type = fields.Selection([
        ('scorecard', 'Performance Scorecard'),
        ('warning', 'Performance Warning Notice Counter'),
    ], string='Report', required=True, readonly=True)

    # The date, not the data, says whether the report is in: a month with no
    # escalations is a valid report.
    generated_date = fields.Datetime(string='Generated', readonly=True)
    report_data = fields.Json(readonly=True)
    line_count = fields.Integer(string='Lines', readonly=True,
                                help="Team members on the scorecard, or cases on the warning counter.")
    scorecard_log_id = fields.Many2one('mis.performance.report.log', string='Scorecard Log',
                                       readonly=True, ondelete='set null')

    report_xlsx = fields.Binary(string='Excel', readonly=True, attachment=True)
    report_xlsx_name = fields.Char(readonly=True)
    report_pdf = fields.Binary(string='PDF', readonly=True, attachment=True)
    report_pdf_name = fields.Char(readonly=True)

    recipient_ids = fields.Many2many('res.users', string='Recipients', readonly=True)
    mail_ids = fields.Many2many('mail.mail', string='Emails', readonly=True)
    state = fields.Selection([
        ('ready', 'Ready — Not Sent'),
        ('failed', 'Delivery Failed'),
        ('sent', 'Sent'),
    ], string='Status', compute='_compute_state', compute_sudo=True)

    _sql_constraints = [
        ('period_unique', 'unique(period_date, report_type)',
         'There is already an email for this report and period.'),
    ]

    @api.depends('mail_ids.state')
    def _compute_state(self):
        for rec in self:
            mails = rec.mail_ids.filtered(lambda m: m.state != 'cancel')
            if not mails:
                rec.state = 'ready'
            elif all(m.state in ('sent', 'received') for m in mails):
                rec.state = 'sent'
            elif any(m.state == 'exception' for m in mails):
                rec.state = 'failed'
            else:
                rec.state = 'ready'

    # ─────────────────────────────────────────────────────────────────────
    # Collecting the report
    # ─────────────────────────────────────────────────────────────────────
    @contextmanager
    def _exclusive_run(self):
        """Let one run send at a time, so a scheduled action and the Send
        button (or a double click on it) cannot email somebody twice.

        The lock is session-level so that it survives the commits, and the
        commit right after taking it gives this run a snapshot that includes
        whatever the previous one just saved."""
        if _is_testing():
            yield
            return
        cr = self.env.cr
        cr.execute("SELECT pg_advisory_lock(hashtext(%s))", [self._name])
        try:
            cr.commit()
            yield
            cr.commit()
        except BaseException:
            cr.rollback()
            raise
        finally:
            cr.execute("SELECT pg_advisory_unlock(hashtext(%s))", [self._name])

    @api.model
    def _store_report(self, report_type, period_date, rows, log=None):
        """Save a generated report on its record for the month; returns it."""
        period_date = period_date.replace(day=1)
        record = self.sudo().search([
            ('period_date', '=', period_date), ('report_type', '=', report_type)], limit=1)
        if not record:
            record = self.sudo().create({
                'period_date': period_date,
                'period_label': period_date.strftime('%b %Y'),
                'report_type': report_type,
            })
        record.write({
            'generated_date': fields.Datetime.now(),
            'report_data': rows,
            'line_count': len(rows),
            'scorecard_log_id': log.id if log else False,
            'report_xlsx': log.report_file if log else False,
            'report_xlsx_name': log.report_filename if log else False,
        })
        return record

    # ─────────────────────────────────────────────────────────────────────
    # Sending
    # ─────────────────────────────────────────────────────────────────────
    def _get_recipients(self):
        """{normalised address: user} over this report's own recipients."""
        self.ensure_one()
        if self.report_type == 'scorecard':
            users = self.env['mis.performance.report.log']._scorecard_recipients()
        else:
            users = self.env['mis.warning.notice']._hr_users()
        recipients = {}
        for user in users.sudo().filtered('active'):
            address = email_normalize(user.email)
            if address:
                recipients.setdefault(address, user)
        return recipients

    def _send_report(self):
        """Email this report to every recipient who has not had it yet."""
        self.ensure_one()
        # Saved before anything is rendered or sent, so a failure from here on
        # never costs the generated report.
        if not _is_testing():
            self.env.cr.commit()

        recipients = self._get_recipients()
        handled = {email_normalize(m.email_to)
                   for m in self.mail_ids if m.state in HANDLED_MAIL_STATES}
        pending = [address for address in recipients if address not in handled]
        if not pending:
            _logger.info("MIS %s %s: %s", self.report_type, self.period_label,
                         'already sent to every recipient.' if recipients
                         else 'no recipients configured, saved in Odoo only.')
            return

        attachments = self._build_attachments()
        template = self.env.ref(REPORTS[self.report_type][0])
        # A failed mail left in the queue could be retried by hand later and
        # would then reach the recipient a second time.
        self.mail_ids.filtered(lambda m: m.state == 'exception').write({'state': 'cancel'})
        mails = self.env['mail.mail'].sudo()
        for address in pending:
            mails |= mails.browse(template.send_mail(self.id, force_send=False, email_values={
                'email_to': address,
                'attachment_ids': [(6, 0, attachments.ids)],
            }))
        self.write({
            'mail_ids': [(4, mail.id) for mail in mails],
            'recipient_ids': [(6, 0, [user.id for user in recipients.values()])],
        })
        mails.send(auto_commit=not _is_testing())

        failed = mails.filtered(lambda m: m.state != 'sent')
        if failed:
            _logger.warning(
                "MIS %s %s: %s of %s email(s) not delivered: %s",
                self.report_type, self.period_label, len(failed), len(mails), failed[0].failure_reason or '')
        self.scorecard_log_id.write({
            'recipient_ids': [(6, 0, self.recipient_ids.ids)],
            'email_sent': self.state == 'sent',
        })

    def action_send(self):
        """Send, or retry the recipients whose email failed."""
        self.ensure_one()
        if not self._get_recipients():
            raise UserError(_("No recipients are configured."))
        record = self.sudo()
        with record._exclusive_run():
            record._send_report()
        return True

    # ─────────────────────────────────────────────────────────────────────
    # Files
    # ─────────────────────────────────────────────────────────────────────
    def _build_attachments(self):
        """The PDF, plus the Excel when the report has one (scorecard only)."""
        self.ensure_one()
        _template, report_name, file_name = REPORTS[self.report_type]
        pdf = self.env['ir.actions.report']._render_qweb_pdf(report_name, self.ids)[0]
        self.write({
            'report_pdf': base64.b64encode(pdf),
            'report_pdf_name': f"{file_name}_{self.period_date.strftime('%Y_%m')}.pdf",
        })
        return self.env['ir.attachment'].create([{
            'name': self[f'{field}_name'],
            'datas': self[field],
            'res_model': self._name,
            'res_id': self.id,
            'mimetype': mimetype,
        } for field, mimetype in (
            ('report_xlsx', XLSX_MIMETYPE),
            ('report_pdf', 'application/pdf'),
        ) if self[field]])

    @api.model
    def _logo_data_uri(self):
        """The KGRN logo for the PDFs, embedded so that it never depends on
        the company settings or on wkhtmltopdf reaching the web server."""
        with file_open('mis_report_kgrn/static/src/img/kgrn_logo.png', 'rb') as logo:
            return 'data:image/png;base64,' + base64.b64encode(logo.read()).decode()

    def _scorecard_groups(self):
        """Department groups and grand totals, for the PDF."""
        return self.env['mis.performance.report.log']._group_scorecard(self.report_data or [])

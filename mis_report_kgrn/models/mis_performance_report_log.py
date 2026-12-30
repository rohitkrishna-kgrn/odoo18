import base64
import io
import logging

from dateutil.relativedelta import relativedelta

from odoo import models, fields, api

_logger = logging.getLogger(__name__)


class MisPerformanceReportLog(models.Model):
    """Monthly Performance Scorecard run: one record per (period, generation),
    holding the generated xlsx (in Odoo, for audit) and who it was emailed to.
    Created by the ir.cron `_cron_generate_monthly_scorecard` on the 1st of
    every month for the prior month.

    The email itself (Excel + PDF) is sent by mis.monthly.report.email."""
    _name = 'mis.performance.report.log'
    _description = 'MIS Performance Scorecard — Monthly Report Log'
    _order = 'period_date desc'

    name = fields.Char(compute='_compute_name', store=True)
    period_date = fields.Date(string='Period', required=True, readonly=True)
    period_label = fields.Char(string='Month', required=True, readonly=True)
    generated_date = fields.Datetime(default=fields.Datetime.now, readonly=True)
    line_count = fields.Integer(string='Team Members', readonly=True)
    report_file = fields.Binary(string='Scorecard (xlsx)', readonly=True, attachment=True)
    report_filename = fields.Char(readonly=True)
    recipient_ids = fields.Many2many('res.users', string='Sent To', readonly=True)
    email_sent = fields.Boolean(readonly=True)

    @api.depends('period_label')
    def _compute_name(self):
        for rec in self:
            rec.name = f"Performance Scorecard — {rec.period_label}" if rec.period_label \
                else 'Performance Scorecard'

    @api.model
    def _cron_generate_monthly_scorecard(self):
        """Called monthly by ir.cron; generates the scorecard for the
        previous calendar month (e.g. runs Sep 1 → covers August)."""
        today = fields.Date.context_today(self)
        period_date = today.replace(day=1) - relativedelta(months=1)
        Email = self.env['mis.monthly.report.email']
        with Email._exclusive_run():
            log, rows = self._generate_scorecard(period_date)
            Email._store_report('scorecard', period_date, rows, log)._send_report()

    @api.model
    def _scorecard_recipients(self):
        """Members of "Performance Scorecard Recipient" (ticked on the user
        form for department heads and the Managing Partner) and "MIS HR"."""
        users = self.env['res.users']
        for xmlid in ('mis_report_kgrn.group_mis_scorecard_recipient',
                      'mis_report_kgrn.group_mis_hr'):
            group = self.env.ref(xmlid, raise_if_not_found=False)
            if group:
                users |= group.users
        return users

    @api.model
    def _generate_scorecard(self, period_date):
        """Build the xlsx for `period_date` (any date within the target
        month) and save it as a log record.

        Returns ``(log, rows)``."""
        performance_lines = self.env['mis.performance.line'].sudo().search(
            [('period_date', '=', period_date.replace(day=1))],
            order='department_id, employee_name',
        )
        period_label = period_date.strftime('%b %Y')

        rows = []
        for line in performance_lines:
            rows.append({
                'department_id': line.department_id.name or 'Unassigned',
                'employee_name': line.employee_name,
                'performance_team': (line.performance_team or '').title(),
                'office_location': line.office_location,
                'period_label': line.period_label,
                'monthly_ctc': line.monthly_ctc,
                'monthly_obligation': line.monthly_obligation,
                # Explains a reduced obligation on the face of the scorecard,
                # so a department head reading the xlsx can tell a new joiner's
                # ramp-up target apart from a mis-keyed CTC.
                'ramp_stage': line.ramp_stage,
                'total_revenue': line.total_revenue,
                'achievement_pct': line.achievement_pct,
                'rag_status': line.rag_status,
                'invoices_raised_count': line.invoices_raised_count,
                'invoices_raised_amount': line.invoices_raised_amount,
                'payments_collected_amount': line.payments_collected_amount,
            })

        file_data = self._render_xlsx(period_label, rows)
        filename = f"Performance_Scorecard_{period_date.strftime('%Y_%m')}.xlsx"

        log = self.create({
            'period_date': period_date.replace(day=1),
            'period_label': period_label,
            'line_count': len(rows),
            'report_file': file_data,
            'report_filename': filename,
        })

        return log, rows

    def _render_xlsx(self, period_label, rows):
        import xlsxwriter

        output = io.BytesIO()
        workbook = xlsxwriter.Workbook(output, {'in_memory': True})
        self._write_scorecard_sheet(workbook, period_label, rows)
        workbook.close()
        return base64.b64encode(output.getvalue())

    @api.model
    def _group_scorecard(self, rows):
        """Rows grouped by department, with totals: ``(groups, grand)`` where
        each group is ``{'name', 'rows', 'totals'}``.

        Aggregate achievement is summed-revenue / summed-obligation — never an
        average of per-employee percentages, which would let a single
        over-performer mask a department that is short."""
        def totals(subset):
            result = {key: sum(row[key] or 0 for row in subset) for key in (
                'monthly_ctc', 'monthly_obligation', 'total_revenue',
                'invoices_raised_count', 'invoices_raised_amount',
                'payments_collected_amount')}
            obligation = result['monthly_obligation']
            result['achievement_pct'] = (
                result['total_revenue'] / obligation * 100 if obligation else 0)
            return result

        grouped = {}
        for row in rows:
            grouped.setdefault(row['department_id'], []).append(row)
        groups = [{'name': name, 'rows': dept_rows, 'totals': totals(dept_rows)}
                  for name, dept_rows in grouped.items()]
        return groups, totals(rows)

    @api.model
    def _write_scorecard_sheet(self, workbook, period_label, rows):
        """One sheet, grouped by department: a shaded department header row,
        that department's employees underneath, a subtotal row, then the
        next department — ending in a grand total row."""
        sheet = workbook.add_worksheet(f'Scorecard {period_label}'[:31])

        fmt_header = workbook.add_format({
            'bold': True, 'bg_color': '#714B67', 'font_color': '#ffffff',
            'border': 1, 'valign': 'vcenter', 'text_wrap': True,
        })
        fmt_dept = workbook.add_format({
            'bold': True, 'bg_color': '#d9d2e9', 'border': 1, 'valign': 'vcenter',
        })
        fmt_text = workbook.add_format({'border': 1, 'valign': 'vcenter'})
        fmt_num = workbook.add_format({'border': 1, 'valign': 'vcenter', 'num_format': '#,##0.00'})
        fmt_int = workbook.add_format({'border': 1, 'valign': 'vcenter', 'num_format': '#,##0'})
        fmt_subtotal_label = workbook.add_format({'bold': True, 'border': 1, 'bg_color': '#f3f0f7'})
        fmt_subtotal_num = workbook.add_format({
            'bold': True, 'border': 1, 'bg_color': '#f3f0f7', 'num_format': '#,##0.00',
        })
        fmt_total_label = workbook.add_format({'bold': True, 'border': 1, 'bg_color': '#e9ecef'})
        fmt_total_num = workbook.add_format({
            'bold': True, 'border': 1, 'bg_color': '#e9ecef', 'num_format': '#,##0.00',
        })

        # RAG fills — applied to the Status cell only, so the row stays readable
        fmt_rag = {
            'Green': workbook.add_format({
                'border': 1, 'valign': 'vcenter', 'align': 'center', 'bold': True,
                'bg_color': '#c6efce', 'font_color': '#006100'}),
            'Amber': workbook.add_format({
                'border': 1, 'valign': 'vcenter', 'align': 'center', 'bold': True,
                'bg_color': '#ffeb9c', 'font_color': '#9c6500'}),
            'Red': workbook.add_format({
                'border': 1, 'valign': 'vcenter', 'align': 'center', 'bold': True,
                'bg_color': '#ffc7ce', 'font_color': '#9c0006'}),
            'N/A': workbook.add_format({
                'border': 1, 'valign': 'vcenter', 'align': 'center',
                'bg_color': '#f2f2f2', 'font_color': '#808080'}),
        }
        fmt_pct = workbook.add_format({
            'border': 1, 'valign': 'vcenter', 'num_format': '#,##0.0"%"'})
        fmt_subtotal_pct = workbook.add_format({
            'bold': True, 'border': 1, 'bg_color': '#f3f0f7', 'num_format': '#,##0.0"%"'})
        fmt_total_pct = workbook.add_format({
            'bold': True, 'border': 1, 'bg_color': '#e9ecef', 'num_format': '#,##0.0"%"'})

        headers = ['Employee', 'Team', 'Office', 'Month',
                   'Monthly CTC (AED)', 'Minimum Obligation (AED)',
                   'Ramp-up Stage',
                   'Revenue / Work Completed (AED)', 'Achievement % (vs Obligation)',
                   'Status',
                   'Invoices Raised (No.)', 'Invoices Raised (AED)',
                   'Payments Collected (AED)']
        widths = [24, 12, 10, 10, 16, 20, 18, 24, 20, 10, 18, 18, 20]
        for c, (label, width) in enumerate(zip(headers, widths)):
            sheet.write(0, c, label, fmt_header)
            sheet.set_column(c, c, width)
        sheet.freeze_panes(1, 0)

        groups, grand_totals = self._group_scorecard(rows)
        r = 1

        for group in groups:
            dept_name, dept_totals = group['name'], group['totals']
            sheet.merge_range(r, 0, r, len(headers) - 1, dept_name, fmt_dept)
            r += 1
            for row in group['rows']:
                sheet.write(r, 0, row['employee_name'], fmt_text)
                sheet.write(r, 1, row['performance_team'], fmt_text)
                sheet.write(r, 2, row['office_location'], fmt_text)
                sheet.write(r, 3, row['period_label'], fmt_text)
                sheet.write_number(r, 4, row['monthly_ctc'] or 0, fmt_num)
                sheet.write_number(r, 5, row['monthly_obligation'] or 0, fmt_num)
                sheet.write(r, 6, row['ramp_stage'] or '', fmt_text)
                sheet.write_number(r, 7, row['total_revenue'] or 0, fmt_num)
                sheet.write_number(r, 8, row['achievement_pct'] or 0, fmt_pct)
                status = row['rag_status'] or 'N/A'
                sheet.write(r, 9, status, fmt_rag.get(status, fmt_text))
                sheet.write_number(r, 10, row['invoices_raised_count'] or 0, fmt_int)
                sheet.write_number(r, 11, row['invoices_raised_amount'] or 0, fmt_num)
                sheet.write_number(r, 12, row['payments_collected_amount'] or 0, fmt_num)
                r += 1

            sheet.write(r, 0, f'{dept_name} Subtotal', fmt_subtotal_label)
            for c in (1, 2, 3):
                sheet.write(r, c, '', fmt_subtotal_label)
            sheet.write_number(r, 4, dept_totals['monthly_ctc'], fmt_subtotal_num)
            sheet.write_number(r, 5, dept_totals['monthly_obligation'], fmt_subtotal_num)
            sheet.write(r, 6, '', fmt_subtotal_label)
            sheet.write_number(r, 7, dept_totals['total_revenue'], fmt_subtotal_num)
            sheet.write_number(r, 8, dept_totals['achievement_pct'], fmt_subtotal_pct)
            sheet.write(r, 9, '', fmt_subtotal_label)
            sheet.write_number(r, 10, dept_totals['invoices_raised_count'], fmt_subtotal_num)
            sheet.write_number(r, 11, dept_totals['invoices_raised_amount'], fmt_subtotal_num)
            sheet.write_number(r, 12, dept_totals['payments_collected_amount'], fmt_subtotal_num)
            r += 1

        sheet.write(r, 0, 'Grand Total', fmt_total_label)
        for c in (1, 2, 3):
            sheet.write(r, c, '', fmt_total_label)
        sheet.write_number(r, 4, grand_totals['monthly_ctc'], fmt_total_num)
        sheet.write_number(r, 5, grand_totals['monthly_obligation'], fmt_total_num)
        sheet.write(r, 6, '', fmt_total_label)
        sheet.write_number(r, 7, grand_totals['total_revenue'], fmt_total_num)
        sheet.write_number(r, 8, grand_totals['achievement_pct'], fmt_total_pct)
        sheet.write(r, 9, '', fmt_total_label)
        sheet.write_number(r, 10, grand_totals['invoices_raised_count'], fmt_total_num)
        sheet.write_number(r, 11, grand_totals['invoices_raised_amount'], fmt_total_num)
        sheet.write_number(r, 12, grand_totals['payments_collected_amount'], fmt_total_num)
        r += 1

        sheet.autofilter(0, 0, r - 1, len(headers) - 1)

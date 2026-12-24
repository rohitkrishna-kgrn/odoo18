"""Monthly Leave & Weekly-Off report: paid leave, Loss of Pay, paid and unpaid weekly offs
per employee and leave month (26th - 25th), with the day-by-day reason behind each figure.
Rows are (re)generated from Leave > Reports > Leave & Weekly Off Report."""
import base64
import io
from datetime import date, datetime, time, timedelta

from pytz import UTC

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .leave_period import leave_month_bounds, leave_month_label
from .weekly_off import DUBAI_TZ

KIND_LABELS = {
    'outside': 'Outside employment',
    'weekly_off': 'Weekly off',
    'holiday': 'Public holiday',
    'working': 'Working day',
}
MONTHS = [(str(m), date(2000, m, 1).strftime('%B')) for m in range(1, 13)]


class LeaveWeekoffReport(models.Model):
    _name = 'leave.weekoff.report'
    _description = 'Leave & Weekly Off Report'
    _order = 'period_anchor desc, country, employee_name'
    _rec_name = 'employee_name'

    period_anchor = fields.Date(string='Leave Month (anchor)', required=True, index=True)
    period_label = fields.Char(string='Leave Month')
    date_from = fields.Date(string='From')
    date_to = fields.Date(string='To')
    country = fields.Selection([('india', 'India'), ('dubai', 'Dubai')], string='Country')
    employee_id = fields.Many2one('hr.employee', string='Employee', index=True, ondelete='cascade')
    user_id = fields.Many2one('res.users', string='User')
    employee_name = fields.Char(string='Employee Name')
    employee_code = fields.Char(string='Employee ID')
    department_name = fields.Char(string='Department')
    company_id = fields.Many2one('res.company', string='Company')
    applied_in_payroll = fields.Boolean(
        string='Rules Applied in Payroll',
        help="The country's weekly-off policy had 'Apply in Payroll' ticked when this row was generated.")

    working_days = fields.Float(string='Working Days', digits=(16, 2))
    worked_days = fields.Float(string='Actual Working Days', digits=(16, 2))
    paid_leave = fields.Float(string='Paid Leave', digits=(16, 2))
    unpaid_leave = fields.Float(string='Unpaid Leave (LOP)', digits=(16, 2),
                                help="Loss of Pay leave, plus leave beyond the balance.")
    absent_days = fields.Float(string='Absent (not deducted)', digits=(16, 2),
                               help="Working days without attendance or leave (strict attendance only). "
                                    "Shown, not deducted.")
    holidays = fields.Float(string='Public Holidays', digits=(16, 2))
    weekly_off_days = fields.Float(string='Weekly Offs', digits=(16, 2))
    weekly_off_paid = fields.Float(string='Paid Weekly Offs', digits=(16, 2))
    weekly_off_unpaid = fields.Float(string='Unpaid Weekly Offs', digits=(16, 2))
    weekly_off_sandwich = fields.Float(string='of which Sandwich', digits=(16, 2))
    late_login_days = fields.Float(string='Late Login Days', digits=(16, 2))
    total_lop = fields.Float(string='Total LOP Days', digits=(16, 2),
                             help="Unpaid Leave + Unpaid Weekly Offs + Late Login Days.")
    outside_days = fields.Float(string='Days Outside Employment', digits=(16, 2))
    day_ids = fields.One2many('leave.weekoff.report.day', 'report_id', string='Days')
    generated_on = fields.Datetime(string='Generated On')

    # ------------------------------------------------------------ generation
    @api.model
    def _late_login_days(self, employee, date_from, date_to):
        if not employee:
            return 0.0
        Attendance = self.env['hr.attendance'].sudo()
        atts = Attendance.search([
            ('employee_id', '=', employee.id),
            ('check_in', '>=', datetime.combine(date_from - timedelta(days=1), time.min)),
            ('check_in', '<=', datetime.combine(date_to + timedelta(days=1), time.max)),
        ])
        count = 0
        for att in atts:
            if not att.check_in:
                continue
            local = att.check_in.replace(tzinfo=UTC).astimezone(DUBAI_TZ)
            if not (date_from <= local.date() <= date_to):
                continue
            if Attendance._is_late_checkin(employee, local):
                _ordinal, deducted = Attendance.get_late_login_grace_status(employee, local)
                if deducted:
                    count += 1
        return count * 0.5

    @api.model
    def generate(self, anchor, employees):
        """(Re)build the rows of one leave month for these employees; returns them."""
        anchor = fields.Date.to_date(anchor).replace(day=1)
        date_from, date_to = leave_month_bounds(anchor)
        Policy = self.env['leave.weekoff.policy'].sudo()
        old = self.sudo().search([('period_anchor', '=', anchor), ('employee_id', 'in', employees.ids)])
        old.unlink()
        vals_list = []
        for emp in employees.sudo():
            user = emp.user_id
            country = user.country if user else False
            policy = Policy._for_country(country)
            if not policy:
                continue
            window = (None, emp.departure_date or None)
            res = policy.classify(user, emp, date_from, date_to, window=window)
            s = res['summary']
            late = self._late_login_days(emp, date_from, date_to)
            day_vals = []
            for d in sorted(res['days']):
                info = res['days'][d]
                status = KIND_LABELS[info['kind']]
                if info['kind'] == 'weekly_off':
                    status = 'Paid weekly off' if info['weekoff_paid'] else 'Unpaid weekly off'
                elif info['kind'] == 'working':
                    parts = []
                    if info['paid_leave']:
                        parts.append('Paid leave %g' % info['paid_leave'])
                    if info['unpaid_leave']:
                        parts.append('LOP leave %g' % info['unpaid_leave'])
                    if info['worked']:
                        parts.append('Worked %g' % info['worked'])
                    if info['absent']:
                        parts.append('Absent %g' % info['absent'])
                    status = ', '.join(parts) or status
                day_vals.append((0, 0, {
                    'date': d,
                    'kind': info['kind'],
                    'status': status,
                    'leave_name': info['leave_name'] or False,
                    'attended': info['attended'],
                    'lop': (info['unpaid_leave'] if info['kind'] == 'working' else 0.0)
                    + (1.0 if info['kind'] == 'weekly_off' and not info['weekoff_paid'] else 0.0),
                    'reason': info['reason'] or False,
                }))
            unpaid_wo = s.get('weekly_off_unpaid', 0.0)
            vals_list.append({
                'period_anchor': anchor,
                'period_label': leave_month_label(anchor),
                'date_from': date_from,
                'date_to': date_to,
                'country': country,
                'employee_id': emp.id,
                'user_id': user.id,
                'employee_name': emp.name,
                'employee_code': getattr(emp, 'employee_no', False) or emp.barcode or str(emp.id),
                'department_name': emp.department_id.name or False,
                'company_id': emp.company_id.id,
                'applied_in_payroll': policy.apply_in_payroll,
                'working_days': s.get('working_days', 0.0),
                'worked_days': s.get('worked_days', 0.0),
                'paid_leave': s.get('paid_leave', 0.0),
                'unpaid_leave': s.get('unpaid_leave', 0.0),
                'absent_days': s.get('absent_days', 0.0),
                'holidays': s.get('holidays', 0.0),
                'weekly_off_days': s.get('weekly_off_days', 0.0),
                'weekly_off_paid': s.get('weekly_off_paid', 0.0),
                'weekly_off_unpaid': unpaid_wo,
                'weekly_off_sandwich': s.get('weekly_off_sandwich', 0.0),
                'late_login_days': late,
                'total_lop': s.get('unpaid_leave', 0.0) + unpaid_wo + late,
                'outside_days': s.get('outside_days', 0.0),
                'generated_on': fields.Datetime.now(),
                'day_ids': day_vals,
            })
        return self.sudo().create(vals_list)


class LeaveWeekoffReportDay(models.Model):
    _name = 'leave.weekoff.report.day'
    _description = 'Leave & Weekly Off Report - Day'
    _order = 'date'

    report_id = fields.Many2one('leave.weekoff.report', required=True, ondelete='cascade', index=True)
    date = fields.Date(string='Date')
    weekday = fields.Char(string='Day', compute='_compute_weekday')
    kind = fields.Selection(list(KIND_LABELS.items()), string='Day Type')
    status = fields.Char(string='Status')
    leave_name = fields.Char(string='Leave / Holiday')
    attended = fields.Boolean(string='Check-in')
    lop = fields.Float(string='LOP', digits=(16, 2))
    reason = fields.Char(string='Weekly-Off Reason')

    @api.depends('date')
    def _compute_weekday(self):
        for rec in self:
            rec.weekday = rec.date.strftime('%A') if rec.date else False


XLSX_COLUMNS = [
    ('employee_name', 'Employee Name'), ('employee_code', 'Employee ID'), ('department_name', 'Department'),
    ('country', 'Country'), ('period_label', 'Leave Month'), ('working_days', 'Working Days'),
    ('worked_days', 'Actual Working Days'), ('paid_leave', 'Paid Leave'), ('unpaid_leave', 'Unpaid Leave (LOP)'),
    ('holidays', 'Public Holidays'), ('weekly_off_days', 'Weekly Offs'), ('weekly_off_paid', 'Paid Weekly Offs'),
    ('weekly_off_unpaid', 'Unpaid Weekly Offs'), ('weekly_off_sandwich', 'of which Sandwich'),
    ('late_login_days', 'Late Login Days'),
    ('total_lop', 'Total LOP Days'), ('absent_days', 'Absent (not deducted)'),
    ('applied_in_payroll', 'Rules Applied in Payroll'),
]


class LeaveWeekoffReportWizard(models.TransientModel):
    _name = 'leave.weekoff.report.wizard'
    _description = 'Generate Leave & Weekly Off Report'

    def _default_month(self):
        today = fields.Date.context_today(self)
        anchor = today.replace(day=1) if today.day < 26 else (today.replace(day=1) + _one_month())
        return str(anchor.month)

    def _default_year(self):
        today = fields.Date.context_today(self)
        anchor = today.replace(day=1) if today.day < 26 else (today.replace(day=1) + _one_month())
        return anchor.year

    month = fields.Selection(MONTHS, string='Leave Month', required=True, default=_default_month,
                             help="A leave month runs from the 26th of the previous month to the 25th.")
    year = fields.Integer(string='Year', required=True, default=_default_year)
    country = fields.Selection([('india', 'India'), ('dubai', 'Dubai'), ('both', 'India & Dubai')],
                               string='Country', required=True, default='both')
    employee_ids = fields.Many2many('hr.employee', string='Employees',
                                    help="Leave empty for every active employee of the country.")
    period_label = fields.Char(string='Period', compute='_compute_period_label')
    file_data = fields.Binary(string='File', readonly=True, attachment=False)
    file_name = fields.Char(string='File Name')

    @api.depends('month', 'year')
    def _compute_period_label(self):
        for wiz in self:
            wiz.period_label = leave_month_label(wiz._anchor()) if wiz.month and wiz.year else False

    def _anchor(self):
        self.ensure_one()
        if not (1900 < (self.year or 0) < 2200):
            raise UserError(_("Enter a valid year."))
        return date(self.year, int(self.month), 1)

    def _employees(self):
        self.ensure_one()
        if self.employee_ids:
            return self.employee_ids
        countries = ['india', 'dubai'] if self.country == 'both' else [self.country]
        return self.env['hr.employee'].sudo().search([('user_id.country', 'in', countries)])

    def _generate(self):
        rows = self.env['leave.weekoff.report'].generate(self._anchor(), self._employees())
        if not rows:
            raise UserError(_("No employee with a Leave Location (India / Dubai) was found."))
        return rows

    def action_generate(self):
        rows = self._generate()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Leave & Weekly Off Report - %s') % self.period_label,
            'res_model': 'leave.weekoff.report',
            'view_mode': 'list,form,pivot',
            'domain': [('id', 'in', rows.ids)],
            'target': 'current',
        }

    def action_download_xlsx(self):
        rows = self._generate()
        import xlsxwriter
        output = io.BytesIO()
        book = xlsxwriter.Workbook(output, {'in_memory': True})
        head = book.add_format({'bold': True, 'bg_color': '#D9E1F2', 'border': 1, 'text_wrap': True,
                                'valign': 'top'})
        num = book.add_format({'num_format': '0.##', 'border': 1})
        txt = book.add_format({'border': 1})
        sheet = book.add_worksheet('Summary')
        sheet.write(0, 0, 'Leave & Weekly Off Report - %s' % self.period_label, book.add_format({'bold': True}))
        for c, (_f, label) in enumerate(XLSX_COLUMNS):
            sheet.write(2, c, label, head)
            sheet.set_column(c, c, 22 if c < 5 else 13)
        countries = dict(rows._fields['country']._description_selection(self.env))
        for r, row in enumerate(rows, start=3):
            for c, (fname, _label) in enumerate(XLSX_COLUMNS):
                value = row[fname]
                if fname == 'country':
                    sheet.write(r, c, countries.get(value, ''), txt)
                elif fname == 'applied_in_payroll':
                    sheet.write(r, c, 'Yes' if value else 'No', txt)
                elif isinstance(value, float):
                    sheet.write_number(r, c, value, num)
                else:
                    sheet.write(r, c, value or '', txt)
        days = book.add_worksheet('Day by Day')
        cols = ['Employee Name', 'Date', 'Day', 'Day Type', 'Status', 'Leave / Holiday', 'Check-in', 'LOP',
                'Weekly-Off Reason']
        for c, label in enumerate(cols):
            days.write(0, c, label, head)
            days.set_column(c, c, 24 if c in (0, 4, 8) else 13)
        kinds = dict(KIND_LABELS)
        r = 1
        for row in rows:
            for day in row.day_ids:
                values = [row.employee_name, day.date.strftime('%d-%m-%Y'), day.weekday, kinds.get(day.kind, ''),
                          day.status or '', day.leave_name or '', 'Yes' if day.attended else '', day.lop,
                          day.reason or '']
                for c, value in enumerate(values):
                    if isinstance(value, float):
                        days.write_number(r, c, value, num)
                    else:
                        days.write(r, c, value, txt)
                r += 1
        book.close()
        output.seek(0)
        name = 'Leave_Weekly_Off_Report_%s.xlsx' % self._anchor().strftime('%Y_%m')
        self.write({'file_data': base64.b64encode(output.read()), 'file_name': name})
        return {
            'type': 'ir.actions.act_url',
            'url': '/web/content/?model=%s&id=%s&field=file_data&filename_field=file_name&download=true'
                   % (self._name, self.id),
            'target': 'self',
        }


def _one_month():
    from dateutil.relativedelta import relativedelta
    return relativedelta(months=1)

import babel
from datetime import date, datetime, time, timedelta
from dateutil.relativedelta import relativedelta
from pytz import timezone
from odoo import api, fields, models, tools, _
from odoo.exceptions import UserError, ValidationError
from odoo.http import request
from odoo.addons.leave_management_rk.models.leave_period import current_leave_month_bounds
import base64
from io import BytesIO
from calendar import SUNDAY, SATURDAY
import xlsxwriter
from pytz import UTC

class HrPayslip(models.Model):
    _name = 'hr.payslip'
    _description = 'Pay Slip'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'id desc'

    struct_id = fields.Many2one('hr.payroll.structure', string='Structure',
        help='Defines the rules that have to be applied to this payslip, accordingly '
             'to the contract chosen. If you let empty the field contract, this field isn\'t '
             'mandatory anymore and thus the rules applied will be all the rules set on the '
             'structure of all contracts of the employee valid for the chosen period')
    name = fields.Char(string='Payslip Name')
    number = fields.Char(string='Reference', copy=False)
    employee_id = fields.Many2one('hr.employee', string='Employee', required=True)
    date_from = fields.Date(string='Date From', required=True,
        default=lambda self: current_leave_month_bounds()[0])
    date_to = fields.Date(string='Date To', required=True,
        default=lambda self: current_leave_month_bounds()[1])
    # this is chaos: 4 states are defined, 3 are used ('verify' isn't) and 5 exist ('confirm' seems to have existed)
    state = fields.Selection([
        ('draft', 'Draft'),
        ('verify', 'Waiting'),
        ('done', 'Done'),
        ('cancel', 'Rejected'),
    ], string='Status', index=True, readonly=True, copy=False, default='draft',
        help="""* When the payslip is created the status is \'Draft\'
                \n* If the payslip is under verification, the status is \'Waiting\'.
                \n* If the payslip is confirmed then status is set to \'Done\'.
                \n* When user cancel payslip the status is \'Rejected\'.""")
    line_ids = fields.One2many('hr.payslip.line', 'slip_id', string='Payslip Lines')
    company_id = fields.Many2one(
        'res.company', string='Company', copy=False,
        default=lambda self: self.env.company
    )
    worked_days_line_ids = fields.One2many(
        'hr.payslip.worked_days', 'payslip_id',
        string='Payslip Worked Days', copy=True
    )
    input_line_ids = fields.One2many(
        'hr.payslip.input', 'payslip_id',
        string='Payslip Inputs', copy=True
    )
    paid = fields.Boolean(string='Made Payment Order ? ', copy=False)
    note = fields.Text(string='Internal Note')
    contract_id = fields.Many2one('hr.contract', string='Contract')
    details_by_salary_rule_category = fields.One2many('hr.payslip.line',
        compute='_compute_details_by_salary_rule_category', string='Details by Salary Rule Category')
    credit_note = fields.Boolean(string='Credit Note',
        help="Indicates this payslip has a refund of another")
    payslip_run_id = fields.Many2one('hr.payslip.run', string='Payslip Batches', copy=False)
    payslip_count = fields.Integer(compute='_compute_payslip_count', string="Payslip Computation Details")
    work_days = fields.Float(compute='_compute_lop_paid_days', string='Work Days')
    lop_days = fields.Float(compute='_compute_lop_paid_days', string='LOP Days')
    paid_days = fields.Float(compute='_compute_lop_paid_days', string='Paid Days')

    # ---- India: Basic Salary & Employee Provident Fund (set by Compute Sheet) ----
    # Salary After LOP = Wage - Loss of Pay = (Wage / Total Days) x Payable Days.
    # Basic Salary: Salary After LOP at or above the threshold (25,000) -> the
    # contract's Basic Salary, unchanged (empty on the contract = 0); below it ->
    # 70% of Salary After LOP, for this payslip only. EPF = Basic x 12%.
    # The contract itself is never written.
    # The BASIC, ALLOWANCE and EPF salary rules read these through `india_pf`.
    pf_india = fields.Boolean(string='India Basic & EPF', readonly=True, copy=False)
    pf_salary = fields.Float(string='Salary', digits=(16, 2), readonly=True, copy=False,
                             help="The contract wage.")
    pf_lop_amount = fields.Float(string='LOP Deduction', digits=(16, 2), readonly=True, copy=False,
                                 help="The Loss of Pay rule's amount on this payslip.")
    pf_salary_after_lop = fields.Float(string='Salary After LOP', digits=(16, 2), readonly=True, copy=False)
    pf_contract_basic = fields.Float(string='Contract Basic Salary', digits=(16, 2), readonly=True, copy=False,
                                     help="Basic Salary on the employee's contract (Salary Information).")
    pf_basic_source = fields.Selection([
        ('contract', 'Contract Basic Salary'),
        ('percent', '% of Salary After LOP'),
    ], string='Basic Salary Based On', readonly=True, copy=False,
        help="Salary After LOP at or above the threshold: the contract's Basic Salary. "
             "Below it: the Basic % of Salary After LOP, for this payslip only.")
    pf_basic = fields.Float(string='Basic Salary', digits=(16, 2), readonly=True, copy=False)
    pf_epf_rate = fields.Float(string='Employee Provident Fund (%)', digits=(16, 2), readonly=True, copy=False)
    pf_epf_amount = fields.Float(string='Employee Provident Fund', digits=(16, 2), readonly=True, copy=False)

    PF_PARAMS = {
        'om_hr_payroll.india_basic_cap': 25000.0,
        'om_hr_payroll.india_basic_percent': 70.0,
        'om_hr_payroll.india_epf_percent': 12.0,
    }

    DUBAI_SICK_POLICY_PARAM = 'om_hr_payroll.dubai_sick_beyond_policy'
    DUBAI_SICK_PERCENT_PARAM = 'om_hr_payroll.dubai_sick_beyond_percent'

    @api.model
    def _dubai_sick_settings(self):
        """Dubai Sick Leave beyond day 45 (Payroll > Settings): 'unpaid', 'percent' (paid at
        the set %) or not configured. beyond_unpaid_share = the part of a day's salary the
        Sick Leave Deduction takes for each such day (None while not configured)."""
        get = self.env['ir.config_parameter'].sudo().get_param
        policy = get(self.DUBAI_SICK_POLICY_PARAM) or ''
        try:
            percent = float(get(self.DUBAI_SICK_PERCENT_PARAM) or 0.0)
        except (TypeError, ValueError):
            percent = 0.0
        share = {'unpaid': 1.0, 'percent': max(0.0, 1.0 - percent / 100.0)}.get(policy)
        return {'policy': policy, 'percent': percent, 'beyond_unpaid_share': share}

    def _check_dubai_sick_policy(self, worked_days):
        """Days beyond day 45 need a configured policy: never assume a pay rate for them."""
        beyond = sum(w.number_of_days for w in worked_days if w.code == 'SICK_BEYOND_DAYS')
        if beyond and self._dubai_sick_settings()['beyond_unpaid_share'] is None:
            raise UserError(_(
                "%(employee)s has %(days)s day(s) of Sick Leave beyond day 45 of the leave year. "
                "Set how those days are paid in Payroll > Configuration > Settings "
                "(Dubai Sick Leave beyond day 45) before computing this payslip.",
                employee=self.employee_id.name, days=beyond))

    @api.model
    def _india_pf_settings(self):
        get = self.env['ir.config_parameter'].sudo().get_param
        res = {}
        for key, default in self.PF_PARAMS.items():
            try:
                res[key.split('.')[-1]] = float(get(key, default))
            except (TypeError, ValueError):
                res[key.split('.')[-1]] = default
        return res

    @api.model
    def _india_pf_breakdown(self, salary, lop_amount, contract_basic, settings=None):
        """The one place Basic Salary and EPF are calculated (India).
        salary: the contract wage; lop_amount: Loss of Pay (positive);
        contract_basic: the contract's Basic Salary (used as-is, never prorated)."""
        settings = settings or self._india_pf_settings()
        after_lop = max(round(salary - abs(lop_amount), 2), 0.0)
        contract_basic = round(contract_basic or 0.0, 2)
        if after_lop >= settings['india_basic_cap']:
            basic, source = contract_basic, 'contract'
        else:
            basic = round(after_lop * settings['india_basic_percent'] / 100.0, 2)
            source = 'percent'
        rate = settings['india_epf_percent']
        return {
            'salary': round(salary, 2),
            'lop_amount': round(abs(lop_amount), 2),
            'salary_after_lop': after_lop,
            'contract_basic': contract_basic,
            'basic_source': source,
            'basic': basic,
            'epf_rate': rate,
            'epf': round(basic * rate / 100.0, 2),
        }

    def _india_pf_values(self, contract, employee, localdict, rules):
        """Basic / EPF figures for one contract of this payslip. LOP comes from
        the structure's own Loss of Pay rule, evaluated on the same worked days,
        so the payslip's LOP line and Salary After LOP always agree."""
        if employee.country_for_leave != 'india':
            return {'applies': False}
        lop = 0.0
        lop_rule = rules.filtered(lambda r: r.code == 'LOP')[:1]
        if lop_rule:
            ld = dict(localdict, result=None, result_qty=1.0, result_rate=100)
            if lop_rule._satisfy_condition(ld):
                amount, qty, rate = lop_rule._compute_rule(ld)
                lop = contract.company_id.currency_id.round(amount * qty * rate / 100.0)
        pf = self._india_pf_breakdown(contract.wage, lop, contract.basic_salary)
        # Earnings always add up to the wage (Gross = wage, Net = Salary After LOP
        # - deductions): after the calculated Basic Salary, the contract's HRA,
        # Special, Conveyance and Medical are paid as far as the wage allows, in
        # that order, and Other Allowance takes the rest.
        remaining = max(round(pf['salary'] - pf['basic'], 2), 0.0)
        for key, field in (('hra', 'hra'), ('da', 'da'), ('travel', 'travel_allowance'),
                           ('medical', 'medical_allowance')):
            pf[key] = min(contract[field] or 0.0, remaining)
            remaining = round(remaining - pf[key], 2)
        pf['allowance'] = remaining
        pf['applies'] = True
        return pf

    @api.depends('worked_days_line_ids.number_of_days')
    def _compute_lop_paid_days(self):
        for slip in self:
            by_code = {line.code: line.number_of_days for line in slip.worked_days_line_ids}
            total = by_code.get('WORK100', 0.0)
            accounted = by_code.get('PRESENT', 0.0) + by_code.get('LEAVE', 0.0) \
                + by_code.get('SICK_FULL_PAY_DAYS', 0.0) + by_code.get('SICK_HALF_PAY_DAYS', 0.0) \
                + by_code.get('SICK_BEYOND_DAYS', 0.0) \
                + by_code.get('SUNDAY', 0.0) + by_code.get('PH', 0.0)
            # Late-login half-days are added on top of the absence days as Loss of Pay.
            # Dubai sick days are not Loss of Pay: their unpaid part is the separate
            # "Sick Leave Deduction" line (SICK_HALF_PAY rule).
            late_login_days = by_code.get('LATE_DEDUCT', 0.0)
            slip.lop_days = max(total - accounted, 0.0) + late_login_days
            # Work Days: the working days of the period, i.e. the days in the period without weekly
            # offs (paid or not) and public holidays; Paid Days = Work Days - Loss of Pay Days.
            slip.work_days = max(total - by_code.get('SUNDAY', 0.0) - by_code.get('WEEKOFF_UNPAID', 0.0)
                                 - by_code.get('PH', 0.0), 0.0)
            slip.paid_days = max(slip.work_days - slip.lop_days, 0.0)

    def _compute_details_by_salary_rule_category(self):
        for payslip in self:
            payslip.details_by_salary_rule_category = payslip.mapped('line_ids').filtered(lambda line: line.category_id)

    def _compute_payslip_count(self):
        for payslip in self:
            payslip.payslip_count = len(payslip.line_ids)

    @api.constrains('date_from', 'date_to')
    def _check_dates(self):
        if any(self.filtered(lambda payslip: payslip.date_from > payslip.date_to)):
            raise ValidationError(_("Payslip 'Date From' must be earlier 'Date To'."))

    def action_payslip_draft(self):
        return self.write({'state': 'draft'})

    def action_payslip_done(self):
        """Mark payslip as done and email the employee that it is available (no PDF attached)."""
        Mail = self.env['mail.mail']
        Attachment = self.env['ir.attachment']
        ReportRef = 'om_hr_payroll.report_payslip'  # Update with your actual report XML ID

        for payslip in self:
            # Set state to done without recomputing worked days or inputs

            employee = payslip.employee_id
            email = employee.work_email

            if not email:
                continue

            # No payslip PDF attached and no salary figure in the email (2026-11-25):
            # the employee opens Payslip > My Payslips in Odoo.

            # Email body
            body_html = f"""
                <p>Dear {employee.name},</p>
                <p>Your payslip for the period <strong>{payslip.date_from}</strong>
                to <strong>{payslip.date_to}</strong> is now available.</p>
                <p><strong>Reference:</strong> {payslip.number}</p>
                <p>For your privacy it is not attached to this email: open Payslip &gt; My Payslips in Odoo to view or download it.</p>
                <br/>
                <p>Regards,<br/>HR Department</p>
            """

            # Send email
            mail = Mail.create({
                'subject': f"Payslip - {payslip.date_from.strftime('%b %Y')}",
                'body_html': body_html,
                'email_to': email,
                'email_from': payslip.company_id.email or 'no-reply@yourcompany.com',
                'auto_delete': True,
            })
            mail.send()

        return self.write({'state': 'done'})


    def action_payslip_cancel(self):
        # if self.filtered(lambda slip: slip.state == 'done'):
        #     raise UserError(_("Cannot cancel a payslip that is done."))
        return self.write({'state': 'cancel'})

    def refund_sheet(self):
        for payslip in self:
            copied_payslip = payslip.copy({'credit_note': True, 'name': _('Refund: ') + payslip.name})
            copied_payslip.compute_sheet()
            copied_payslip.action_payslip_done()
        form_view_ref = self.env.ref('om_om_hr_payroll.view_hr_payslip_form', False)
        list_view_ref = self.env.ref('om_om_hr_payroll.view_hr_payslip_tree', False)
        return {
            'name': (_("Refund Payslip")),
            'view_mode': 'list, form',
            'view_id': False,
            'view_type': 'form',
            'res_model': 'hr.payslip',
            'type': 'ir.actions.act_window',
            'target': 'current',
            'domain': "[('id', 'in', %s)]" % copied_payslip.ids,
            'views': [(list_view_ref and list_view_ref.id or False, 'list'), (form_view_ref and form_view_ref.id or False, 'form')],
            'context': {}
        }

    def action_send_email(self):
        self.ensure_one()
        ir_model_data = self.env['ir.model.data']
        try:
            template_id = self.env.ref('om_hr_payroll.mail_template_payslip').id
        except ValueError:
            template_id = False
        try:
            compose_form_id = ir_model_data._xmlid_lookup('mail.email_compose_message_wizard_form')[1]

        except ValueError:
            compose_form_id = False
        ctx = {
            'default_model': 'hr.payslip',
            'default_res_ids': self.ids,
            'default_use_template': bool(template_id),
            'default_template_id': template_id,
            'default_composition_mode': 'comment',
        }
        return {
            'name': _('Compose Email'),
            'type': 'ir.actions.act_window',
            'view_mode': 'form',
            'res_model': 'mail.compose.message',
            'views': [(compose_form_id, 'form')],
            'view_id': compose_form_id,
            'target': 'new',
            'context': ctx,
        }

    def check_done(self):
        return True

    def unlink(self):
        if any(self.filtered(lambda payslip: payslip.state not in ('draft', 'cancel'))):
            raise UserError(_('You cannot delete a payslip which is not draft or cancelled!'))
        return super(HrPayslip, self).unlink()

    # TODO move this function into hr_contract module, on hr.employee object
    @api.model
    def get_contract(self, employee, date_from, date_to):
        """
        @param employee: recordset of employee
        @param date_from: date field
        @param date_to: date field
        @return: returns the ids of all the contracts for the given employee that need to be considered for the given dates
        """
        # a contract is valid if it ends between the given dates
        clause_1 = ['&', ('date_end', '<=', date_to), ('date_end', '>=', date_from)]
        # OR if it starts between the given dates
        clause_2 = ['&', ('date_start', '<=', date_to), ('date_start', '>=', date_from)]
        # OR if it starts before the date_from and finish after the date_end (or never finish)
        clause_3 = ['&', ('date_start', '<=', date_from), '|', ('date_end', '=', False), ('date_end', '>=', date_to)]
        clause_final = [('employee_id', '=', employee.id), ('state', '=', 'open'), '|', '|'] + clause_1 + clause_2 + clause_3
        return self.env['hr.contract'].search(clause_final).ids

    def compute_sheet(self):
        for payslip in self:
            number = payslip.number or self.env['ir.sequence'].next_by_code('salary.slip')
            # delete old payslip lines
            payslip.line_ids.unlink()
            # set the list of contract for which the rules have to be applied
            # if we don't give the contract, then the rules to apply should be for all current contracts of the employee
            contract_ids = payslip.contract_id.ids or \
                self.get_contract(payslip.employee_id, payslip.date_from, payslip.date_to)
            if not contract_ids:
                raise ValidationError(_("No running contract found for the employee: %s or no contract in the given period" % payslip.employee_id.name))
            payslip._check_dubai_sick_policy(payslip.worked_days_line_ids)
            lines = [(0, 0, line) for line in self._get_payslip_lines(contract_ids, payslip.id)]
            payslip.write({'line_ids': lines, 'number': number})
        return True

    @api.model
    def get_worked_day_lines(self, contracts, date_from, date_to):
        LeaveRequest = self.env['leave.request']
        PublicHoliday = self.env['public.holiday']
        Attendance = self.env['hr.attendance']

        worked_days = []

        date_from_dt = fields.Date.to_date(date_from)
        date_to_dt = fields.Date.to_date(date_to)

        # Total days in period (full period, no exclusion)
        total_days_set = {date_from_dt + timedelta(days=i) for i in range((date_to_dt - date_from_dt).days + 1)}

        # Count Sundays in period
        sundays_set = {d for d in total_days_set if d.weekday() == SUNDAY}

        for contract in contracts:
            employee = contract.employee_id
            user = employee.user_id
            if not user:
                continue
            # Weekly-off & sandwich rules (leave_management_rk leave.weekoff.policy): when the
            # employee's country applies them, only eligible weekly offs are paid; an unpaid
            # weekly off is left out of the paid days, so Loss of Pay picks it up. None = the
            # rules are off: every Sunday is paid, as before.
            weekoff = self.env['leave.weekoff.policy'].payroll_weekly_off(
                user, employee, date_from_dt, date_to_dt,
                window=(contract.date_start or None, contract.date_end or None))
            weekly_off_dates = weekoff['weekly_off_dates'] if weekoff else sundays_set
            paid_weekly_off_dates = weekoff['paid_dates'] if weekoff else sundays_set

            # 1. Approved leave (Leave module). Paid Leave = every approved leave type
            # except Loss of Pay and Permission, whatever the request's Paid tick says.
            approved = LeaveRequest.search([
                ('user_id', '=', user.id),
                ('state', '=', 'approved'),
                ('start_date', '<=', date_to),
                '|', ('end_date', '>=', date_from),
                '&', ('end_date', '=', False), ('start_date', '>=', date_from),
            ])
            lop_type = self.env.ref('leave_management_rk.leave_type_lop', raise_if_not_found=False)
            lop_leaves = approved.filtered(lambda l: lop_type and l.leave_type_id == lop_type)
            paid_leaves = approved.filtered(
                lambda l: not l.leave_type_id.is_permission and l not in lop_leaves)
            half_day_leave_dates = set()
            # Dubai 'Sick Leave - Full Pay' / 'Sick Leave - Half Pay' (picked by the employee,
            # see leave.type.sick_pay_tier) are always Paid Leave for payroll, whatever the approver
            # ticked; the unpaid half of a Half Pay day is charged inside Loss of Pay (see the LOP
            # rule). So for Dubai those days come from the tier split instead of the Paid flag.
            sick_types = LeaveRequest._dubai_sick_leave_types()
            if sick_types and employee.country_for_leave == 'dubai':
                paid_leaves = paid_leaves.filtered(lambda l: l.leave_type_id not in sick_types)
                # Sick days appear as their own Full Pay / Half Pay lines, not in Paid Leave.
                for sick in LeaveRequest.search([
                        ('user_id', '=', user.id), ('state', '=', 'approved'),
                        ('leave_type_id', 'in', sick_types.ids), ('is_half_day', '=', True),
                        ('start_date', '>=', date_from), ('start_date', '<=', date_to)]):
                    half_day_leave_dates.add(sick.start_date)

            def leave_days(leaves):
                """({date: paid days}, {date: unpaid days}) inside this period, at most 1 a
                day (half day 0.5). Unpaid = Loss of Pay leave, or the days of a request that
                went beyond the balance (leave.request.lop_excess_days)."""
                paid, unpaid = {}, {}
                for leave in leaves:
                    for d, p, u in leave._paid_unpaid_units(lop_type):
                        if d < date_from_dt or d > date_to_dt:
                            continue
                        if p:
                            paid[d] = min(paid.get(d, 0.0) + p, 1.0)
                        if u:
                            unpaid[d] = min(unpaid.get(d, 0.0) + u, 1.0)
                return paid, unpaid

            paid_per_day, excess_per_day = leave_days(paid_leaves)
            _none, lop_per_day = leave_days(lop_leaves)
            for d, amount in excess_per_day.items():
                lop_per_day[d] = min(lop_per_day.get(d, 0.0) + amount, 1.0)
            for leave in paid_leaves:
                if leave.is_half_day and leave.start_date:
                    half_day_leave_dates.add(leave.start_date)

            # 2. Public Holidays
            # only the employee's own country's holidays (and those of both countries)
            public_holidays = PublicHoliday.search([
                ('date', '>=', date_from),
                ('date', '<=', date_to),
            ] + PublicHoliday._country_domain(user.country))
            public_holiday_dates = {fields.Date.to_date(ph.date) for ph in public_holidays}
            if weekoff:
                # a holiday on a weekly off is that weekly off (paid or not), never a second day
                public_holiday_dates -= weekly_off_dates

            if public_holiday_dates:
                worked_days.append({
                    'name': 'Public Holiday',
                    'sequence': 20,
                    'code': 'PH',
                    'number_of_days': len(public_holiday_dates),
                    'number_of_hours': len(public_holiday_dates) * 8,
                    'contract_id': contract.id,
                })

            # 3. Attendance Days — days with a paid half-day leave count as 0.5
            attendance_records = Attendance.search([
                ('employee_id', '=', employee.id),
                ('check_in', '>=', datetime.combine(date_from_dt, datetime.min.time()).replace(tzinfo=UTC)),
                ('check_in', '<=', datetime.combine(date_to_dt, datetime.max.time()).replace(tzinfo=UTC)),
            ])
            present_days_set = {att.check_in.astimezone(UTC).date() for att in attendance_records if att.check_in}
            # Paid Leave per day: a day is paid once. Sundays and public holidays are
            # already paid through their own lines and an LOP leave day stays LOP.
            # An approved leave day counts as Paid Leave even when there is a
            # check-in that day; attendance only covers what the leave did not.
            leave_per_day = {}
            for d, amount in paid_per_day.items():
                if d in weekly_off_dates or d in public_holiday_dates:
                    continue
                amount = max(min(amount, 1.0 - lop_per_day.get(d, 0.0)), 0.0)
                if amount:
                    leave_per_day[d] = amount
            present_per_day = {
                d: max(min(0.5 if d in half_day_leave_dates else 1.0, 1.0 - leave_per_day.get(d, 0.0)), 0.0)
                for d in present_days_set}

            if not present_days_set:
                number_of_days = 0.0
                number_of_hours = 0.0
            else:
                number_of_days = sum(present_per_day.values())
                number_of_hours = number_of_days * 8

            worked_days.append({
                'name': 'Present (Attendance)',
                'sequence': 30,
                'code': 'PRESENT',
                'number_of_days': number_of_days,
                'number_of_hours': number_of_hours,
                'contract_id': contract.id,
            })

            total_leave_days = sum(leave_per_day.values())

            if total_leave_days:
                worked_days.append({
                    'name': 'Paid Leave',
                    'sequence': 10,
                    'code': 'LEAVE',
                    'number_of_days': total_leave_days,
                    'number_of_hours': total_leave_days * 8,
                    'contract_id': contract.id,
                })

            # 3b. Late Login Deduction (0.5 day per late check-in beyond the
            # grace period, Asia/Dubai time). Shares hr.attendance's
            # grace-day logic with the Attendance module so the first 5 late
            # check-ins of each 26th->25th period are excused there too.
            _DUBAI_TZ = timezone('Asia/Dubai')
            late_login_count = 0
            for att in attendance_records:
                if not att.check_in:
                    continue
                check_in_dubai = att.check_in.replace(tzinfo=UTC).astimezone(_DUBAI_TZ)
                if not Attendance._is_late_checkin(employee, check_in_dubai):
                    continue
                _ordinal, is_deducted = Attendance.get_late_login_grace_status(employee, check_in_dubai)
                if is_deducted:
                    late_login_count += 1

            if late_login_count:
                late_deduct_days = late_login_count * 0.5
                worked_days.append({
                    'name': 'Late Login Deduction',
                    'sequence': 35,
                    'code': 'LATE_DEDUCT',
                    'number_of_days': late_deduct_days,
                    'number_of_hours': late_deduct_days * 8,
                    'contract_id': contract.id,
                })

            # 3c. Dubai Sick Leave (client requirement 2026-11-30): the employee's
            # approved Sick Leave is counted in date order over the leave year
            # (leave_management_rk get_dubai_sick_pay_split): days 1-15 Full Pay,
            # 16-45 Half Pay, beyond 45 as set in Payroll Settings. Only the day
            # counts are computed here; the "Sick Leave Deduction" salary rule
            # (SICK_HALF_PAY) takes the unpaid part. India is untouched.
            if employee.country_for_leave == 'dubai':
                sick_split = LeaveRequest.get_dubai_sick_pay_split(user, date_from_dt, date_to_dt)
                full_pay_days = sick_split.get('full_pay_days', 0.0)
                half_pay_days = sick_split.get('half_pay_days', 0.0)
                beyond_days = sick_split.get('beyond_days', 0.0)
                # Shown individually: Full Pay needs no deduction (already inside Paid
                # Leave), so this line is informational; Half Pay feeds the LOP rule.
                if full_pay_days:
                    worked_days.append({
                        'name': 'Sick Leave Full Pay',
                        'sequence': 36,
                        'code': 'SICK_FULL_PAY_DAYS',
                        'number_of_days': full_pay_days,
                        'number_of_hours': full_pay_days * 8,
                        'contract_id': contract.id,
                    })
                if half_pay_days:
                    worked_days.append({
                        'name': 'Sick Leave Half Pay',
                        'sequence': 37,
                        'code': 'SICK_HALF_PAY_DAYS',
                        'number_of_days': half_pay_days,
                        'number_of_hours': half_pay_days * 8,
                        'contract_id': contract.id,
                    })
                if beyond_days:
                    worked_days.append({
                        'name': 'Sick Leave beyond Day 45',
                        'sequence': 38,
                        'code': 'SICK_BEYOND_DAYS',
                        'number_of_days': beyond_days,
                        'number_of_hours': beyond_days * 8,
                        'contract_id': contract.id,
                    })

            # 4. Weekly offs in Period: every Sunday, or with the weekly-off rules on, only the
            # eligible (paid) ones. Unpaid weekly offs get their own line for information;
            # they are not paid days, so the Loss of Pay rule counts them.
            worked_days.append({
                'name': 'Weekly Off (paid)' if weekoff else 'Sundays',
                'sequence': 40,
                'code': 'SUNDAY',
                'number_of_days': len(paid_weekly_off_dates),
                'number_of_hours': len(paid_weekly_off_dates) * 8,
                'contract_id': contract.id,
            })
            if weekoff and weekoff['unpaid_dates']:
                unpaid_wo = len(weekoff['unpaid_dates'])
                worked_days.append({
                    'name': 'Unpaid Weekly Off (LOP)',
                    'sequence': 41,
                    'code': 'WEEKOFF_UNPAID',
                    'number_of_days': unpaid_wo,
                    'number_of_hours': unpaid_wo * 8,
                    'contract_id': contract.id,
                })

            # 5. WORK100 - Total Days in period (full)
            worked_days.append({
                'name': 'Total Days in Period',
                'sequence': 99,
                'code': 'WORK100',
                'number_of_days': len(total_days_set),
                'number_of_hours': len(total_days_set) * 8,
                'contract_id': contract.id,
            })

        return worked_days
        
    @api.model
    def get_inputs(self, contracts, date_from, date_to):
        res = []

        structure_ids = contracts.get_all_structures()
        rule_ids = self.env['hr.payroll.structure'].browse(structure_ids).get_all_rules()
        sorted_rule_ids = [id for id, sequence in sorted(rule_ids, key=lambda x:x[1])]
        inputs = self.env['hr.salary.rule'].browse(sorted_rule_ids).mapped('input_ids')

        for contract in contracts:
            for input in inputs:
                input_data = {
                    'name': input.name,
                    'code': input.code,
                    'contract_id': contract.id,
                }
                res += [input_data]
        return res

    @api.model
    def _get_payslip_lines(self, contract_ids, payslip_id):
        def _sum_salary_rule_category(localdict, category, amount):
            if category.parent_id:
                localdict = _sum_salary_rule_category(localdict, category.parent_id, amount)
            localdict['categories'].dict[category.code] = category.code in localdict['categories'].dict and localdict['categories'].dict[category.code] + amount or amount
            return localdict

        class BrowsableObject(object):
            def __init__(self, employee_id, dict, env):
                self.employee_id = employee_id
                self.dict = dict
                self.env = env

            def __getattr__(self, attr):
                return attr in self.dict and self.dict.__getitem__(attr) or 0.0

        class InputLine(BrowsableObject):
            """a class that will be used into the python code, mainly for usability purposes"""
            def sum(self, code, from_date, to_date=None):
                if to_date is None:
                    to_date = fields.Date.today()
                self.env.cr.execute("""
                    SELECT sum(amount) as sum
                    FROM hr_payslip as hp, hr_payslip_input as pi
                    WHERE hp.employee_id = %s AND hp.state = 'done'
                    AND hp.date_from >= %s AND hp.date_to <= %s AND hp.id = pi.payslip_id AND pi.code = %s""",
                    (self.employee_id, from_date, to_date, code))
                return self.env.cr.fetchone()[0] or 0.0

            def deduction_total(self):
                """Sum of all payslip input lines marked as ad-hoc deductions (e.g. Loan
                Deduction, Professional Tax). Uses abs() so HR entering the amount as a
                positive value (as instructed) always reduces Net Salary, regardless of
                the sign actually typed."""
                return sum(abs(line.amount) for line in self.dict.values() if line.is_deduction)

        class WorkedDays(BrowsableObject):
            """a class that will be used into the python code, mainly for usability purposes"""
            def _sum(self, code, from_date, to_date=None):
                if to_date is None:
                    to_date = fields.Date.today()
                self.env.cr.execute("""
                    SELECT sum(number_of_days) as number_of_days, sum(number_of_hours) as number_of_hours
                    FROM hr_payslip as hp, hr_payslip_worked_days as pi
                    WHERE hp.employee_id = %s AND hp.state = 'done'
                    AND hp.date_from >= %s AND hp.date_to <= %s AND hp.id = pi.payslip_id AND pi.code = %s""",
                    (self.employee_id, from_date, to_date, code))
                return self.env.cr.fetchone()

            def sum(self, code, from_date, to_date=None):
                res = self._sum(code, from_date, to_date)
                return res and res[0] or 0.0

            def sum_hours(self, code, from_date, to_date=None):
                res = self._sum(code, from_date, to_date)
                return res and res[1] or 0.0

        class Payslips(BrowsableObject):
            """a class that will be used into the python code, mainly for usability purposes"""

            def sum(self, code, from_date, to_date=None):
                if to_date is None:
                    to_date = fields.Date.today()
                self.env.cr.execute("""SELECT sum(case when hp.credit_note = False then (pl.total) else (-pl.total) end)
                            FROM hr_payslip as hp, hr_payslip_line as pl
                            WHERE hp.employee_id = %s AND hp.state = 'done'
                            AND hp.date_from >= %s AND hp.date_to <= %s AND hp.id = pl.slip_id AND pl.code = %s""",
                            (self.employee_id, from_date, to_date, code))
                res = self.env.cr.fetchone()
                return res and res[0] or 0.0

        #we keep a dict with the result because a value can be overwritten by another rule with the same code
        result_dict = {}
        rules_dict = {}
        worked_days_dict = {}
        inputs_dict = {}
        blacklist = []
        payslip = self.env['hr.payslip'].browse(payslip_id)
        for worked_days_line in payslip.worked_days_line_ids:
            worked_days_dict[worked_days_line.code] = worked_days_line
        for input_line in payslip.input_line_ids:
            inputs_dict[input_line.code] = input_line

        categories = BrowsableObject(payslip.employee_id.id, {}, self.env)
        inputs = InputLine(payslip.employee_id.id, inputs_dict, self.env)
        worked_days = WorkedDays(payslip.employee_id.id, worked_days_dict, self.env)
        payslips = Payslips(payslip.employee_id.id, payslip, self.env)
        rules = BrowsableObject(payslip.employee_id.id, rules_dict, self.env)

        baselocaldict = {'categories': categories, 'rules': rules, 'payslip': payslips, 'worked_days': worked_days, 'inputs': inputs}
        #get the ids of the structures on the contracts and their parent id as well
        contracts = self.env['hr.contract'].browse(contract_ids)
        if len(contracts) == 1 and payslip.struct_id:
            structure_ids = list(set(payslip.struct_id._get_parent_structure().ids))
        else:
            structure_ids = contracts.get_all_structures()
        #get the rules of the structure and thier children
        rule_ids = self.env['hr.payroll.structure'].browse(structure_ids).get_all_rules()
        #run the rules by sequence
        sorted_rule_ids = [id for id, sequence in sorted(rule_ids, key=lambda x:x[1])]
        sorted_rules = self.env['hr.salary.rule'].browse(sorted_rule_ids)

        pf_vals = {'pf_india': False, 'pf_salary': 0.0, 'pf_lop_amount': 0.0, 'pf_salary_after_lop': 0.0,
                   'pf_contract_basic': 0.0, 'pf_basic_source': False,
                   'pf_basic': 0.0, 'pf_epf_rate': 0.0, 'pf_epf_amount': 0.0}
        for contract in contracts:
            employee = contract.employee_id
            localdict = dict(baselocaldict, employee=employee, contract=contract)
            # India Basic Salary / EPF (see _india_pf_values), read by the rules as `india_pf`
            pf = payslip._india_pf_values(contract, employee, localdict, sorted_rules)
            localdict['india_pf'] = BrowsableObject(employee.id, pf, self.env)
            # Dubai Sick Leave beyond day 45, read by the SICK_HALF_PAY rule as `dubai_sick`
            sick = payslip._dubai_sick_settings()
            localdict['dubai_sick'] = BrowsableObject(employee.id, {
                'beyond_unpaid_share': sick['beyond_unpaid_share'] or 0.0}, self.env)
            if pf.get('applies'):
                pf_vals = {'pf_india': True, 'pf_salary': pf['salary'], 'pf_lop_amount': pf['lop_amount'],
                           'pf_salary_after_lop': pf['salary_after_lop'],
                           'pf_contract_basic': pf['contract_basic'], 'pf_basic_source': pf['basic_source'],
                           'pf_basic': pf['basic'],
                           'pf_epf_rate': pf['epf_rate'], 'pf_epf_amount': pf['epf']}
            for rule in sorted_rules:
                key = rule.code + '-' + str(contract.id)
                localdict['result'] = None
                localdict['result_qty'] = 1.0
                localdict['result_rate'] = 100
                #check if the rule can be applied
                if rule._satisfy_condition(localdict) and rule.id not in blacklist:
                    #compute the amount of the rule
                    amount, qty, rate = rule._compute_rule(localdict)
                    #check if there is already a rule computed with that code
                    previous_amount = rule.code in localdict and localdict[rule.code] or 0.0
                    #set/overwrite the amount computed for this rule in the localdict
                    tot_rule = contract.company_id.currency_id.round(amount * qty * rate / 100.0)
                    localdict[rule.code] = tot_rule
                    rules_dict[rule.code] = rule
                    #sum the amount for its salary category
                    localdict = _sum_salary_rule_category(localdict, rule.category_id, tot_rule - previous_amount)
                    #create/overwrite the rule in the temporary results
                    result_dict[key] = {
                        'salary_rule_id': rule.id,
                        'contract_id': contract.id,
                        'name': rule.name,
                        'code': rule.code,
                        'category_id': rule.category_id.id,
                        'sequence': rule.sequence,
                        'appears_on_payslip': rule.appears_on_payslip,
                        'condition_select': rule.condition_select,
                        'condition_python': rule.condition_python,
                        'condition_range': rule.condition_range,
                        'condition_range_min': rule.condition_range_min,
                        'condition_range_max': rule.condition_range_max,
                        'amount_select': rule.amount_select,
                        'amount_fix': rule.amount_fix,
                        'amount_python_compute': rule.amount_python_compute,
                        'amount_percentage': rule.amount_percentage,
                        'amount_percentage_base': rule.amount_percentage_base,
                        'register_id': rule.register_id.id,
                        'amount': amount,
                        'employee_id': contract.employee_id.id,
                        'quantity': qty,
                        'rate': rate,
                    }
                else:
                    #blacklist this rule and its children
                    blacklist += [id for id, seq in rule._recursive_search_of_rules()]

        if payslip:
            payslip.write(pf_vals)

        # Every rule above is still computed (so totals and Net Pay are unaffected), but
        # lines whose total is 0 are not stored - Salary Computation only lists lines with
        # a value. Net Salary is always kept.
        return [
            line for line in result_dict.values()
            if line['code'] == 'NET'
            or round(line['amount'] * line['quantity'] * line['rate'] / 100.0, 2)
        ]

    # YTI TODO To rename. This method is not really an onchange, as it is not in any view
    # employee_id and contract_id could be browse records
    def onchange_employee_id(self, date_from, date_to, employee_id=False, contract_id=False):
        #defaults
        res = {
            'value': {
                'line_ids': [],
                #delete old input lines
                'input_line_ids': [(2, x,) for x in self.input_line_ids.ids],
                #delete old worked days lines
                'worked_days_line_ids': [(2, x,) for x in self.worked_days_line_ids.ids],
                #'details_by_salary_head':[], TODO put me back
                'name': '',
                'contract_id': False,
                'struct_id': False,
            }
        }
        if (not employee_id) or (not date_from) or (not date_to):
            return res
        # Payroll months run 26th -> 25th, so the period belongs to the month it ENDS in
        # (26/02 -> 25/03 is March).
        ttyme = datetime.combine(fields.Date.from_string(date_to), time.min)
        employee = self.env['hr.employee'].browse(employee_id)
        locale = self.env.context.get('lang') or 'en_US'
        res['value'].update({
            'name': _('Salary Slip of %s for %s') % (employee.name, tools.ustr(babel.dates.format_date(date=ttyme, format='MMMM-y', locale=locale))),
            'company_id': employee.company_id.id,
        })

        if not self.env.context.get('contract'):
            #fill with the first contract of the employee
            contract_ids = self.get_contract(employee, date_from, date_to)
        else:
            if contract_id:
                #set the list of contract for which the input have to be filled
                contract_ids = [contract_id]
            else:
                #if we don't give the contract, then the input to fill should be for all current contracts of the employee
                contract_ids = self.get_contract(employee, date_from, date_to)

        if not contract_ids:
            return res
        contract = self.env['hr.contract'].browse(contract_ids[0])
        res['value'].update({
            'contract_id': contract.id
        })
        struct = contract.struct_id
        if not struct:
            return res
        res['value'].update({
            'struct_id': struct.id,
        })
        #computation of the salary input
        contracts = self.env['hr.contract'].browse(contract_ids)
        worked_days_line_ids = self.get_worked_day_lines(contracts, date_from, date_to)
        input_line_ids = self.get_inputs(contracts, date_from, date_to)
        res['value'].update({
            'worked_days_line_ids': worked_days_line_ids,
            'input_line_ids': input_line_ids,
        })
        return res

    @api.onchange('employee_id', 'date_from', 'date_to')
    def onchange_employee(self):
        self.ensure_one()
        if not self.employee_id or not self.date_from or not self.date_to:
            return

        employee = self.employee_id
        date_from = self.date_from
        date_to = self.date_to

        # Set payslip name
        # Month the 26th -> 25th period ends in (26/02 -> 25/03 is March).
        ttyme = datetime.combine(fields.Date.from_string(date_to), time.min)
        locale = self.env.context.get('lang') or 'en_US'
        self.name = _('Salary Slip of %s for %s') % (
            employee.name,
            tools.ustr(babel.dates.format_date(date=ttyme, format='MMMM-y', locale=locale))
        )
        self.company_id = employee.company_id

        # Always fetch contract based on current employee and date range
        contract_ids = self.get_contract(employee, date_from, date_to)
        if not contract_ids:
            return

        self.contract_id = self.env['hr.contract'].browse(contract_ids[0])

        if not self.contract_id.struct_id:
            return

        self.struct_id = self.contract_id.struct_id

        # Refresh worked days
        contracts = self.env['hr.contract'].browse(contract_ids)
        self.worked_days_line_ids = [(5, 0, 0)]  # Clear previous
        worked_days_line_ids = self.get_worked_day_lines(contracts, date_from, date_to)
        worked_days_lines = self.worked_days_line_ids.browse([])
        for r in worked_days_line_ids:
            worked_days_lines += worked_days_lines.new(r)
        self.worked_days_line_ids = worked_days_lines

        # Refresh inputs
        self.input_line_ids = [(5, 0, 0)]  # Clear previous
        input_line_ids = self.get_inputs(contracts, date_from, date_to)
        input_lines = self.input_line_ids.browse([])
        for r in input_line_ids:
            input_lines += input_lines.new(r)
        self.input_line_ids = input_lines


    @api.onchange('contract_id')
    def onchange_contract(self):
        if not self.contract_id:
            self.struct_id = False
        self.with_context(contract=True).onchange_employee()
        return

    def get_salary_line_total(self, code):
        self.ensure_one()
        line = self.line_ids.filtered(lambda line: line.code == code)
        if line:
            return line[0].total
        else:
            return 0.0

    # ------------------------------------------------------------------
    # Payslip report logo helper. The report template used to inline
    # 'data:image/png;base64,%s' % company logo directly, which assumes the
    # stored logo is always a PNG -- wkhtmltopdf's bundled QtWebKit has no
    # WebP decoder, so a WebP company logo silently renders as a broken-image
    # icon (see template_rk/models/account_move.py for the same trap on the
    # invoice PDF). This sniffs the magic bytes and returns '' for anything
    # it can't safely hand to wkhtmltopdf.
    # ------------------------------------------------------------------
    _RK_LOGO_SAFE_MAGIC = (
        (b'\x89PNG\r\n\x1a\n', 'image/png'),
        (b'\xff\xd8\xff', 'image/jpeg'),
        (b'GIF87a', 'image/gif'),
        (b'GIF89a', 'image/gif'),
        (b'BM', 'image/bmp'),
    )

    def _rk_payslip_logo_data_uri(self):
        """data: URI for the payslip's company logo, or '' if there is none
        or the stored format can't be displayed by wkhtmltopdf (e.g. WebP)."""
        self.ensure_one()
        logo = self.employee_id.contract_id.company_id.logo
        if not logo:
            return ''
        try:
            raw = base64.b64decode(logo)
        except Exception:
            return ''
        for magic, mime in self._RK_LOGO_SAFE_MAGIC:
            if raw.startswith(magic):
                return 'data:%s;base64,%s' % (mime, logo.decode('utf-8'))
        return ''


class HrPayslipLine(models.Model):
    _name = 'hr.payslip.line'
    _inherit = 'hr.salary.rule'
    _description = 'Payslip Line'
    _order = 'contract_id, sequence'

    slip_id = fields.Many2one('hr.payslip', string='Pay Slip', required=True, ondelete='cascade')
    salary_rule_id = fields.Many2one('hr.salary.rule', string='Rule', required=True)
    employee_id = fields.Many2one('hr.employee', string='Employee', required=True)
    contract_id = fields.Many2one('hr.contract', string='Contract', required=True, index=True)
    rate = fields.Float(string='Rate (%)', default=100.0)
    amount = fields.Float()
    quantity = fields.Float(default=1.0)
    total = fields.Float(compute='_compute_total', string='Total')

    @api.depends('quantity', 'amount', 'rate')
    def _compute_total(self):
        for line in self:
            line.total = float(line.quantity) * line.amount * line.rate / 100

    @api.onchange('amount', 'quantity', 'rate')
    def _onchange_recompute_net_salary(self):
        """Manually editing any line's Amount/Quantity/Rate in the Salary Computation
        list should keep the Net Salary line in sync, mirroring the NET rule's own
        formula (categories.BASIC + categories.ALW - abs(categories.DED)) instead of only
        reflecting whatever was computed the last time Compute Sheet ran."""
        if self.code == 'NET':
            return
        lines = self.slip_id.line_ids
        net_line = lines.filtered(lambda l: l.code == 'NET')
        if not net_line:
            return
        basic = sum(lines.filtered(lambda l: l.category_id.code == 'BASIC').mapped('total'))
        alw = sum(lines.filtered(lambda l: l.category_id.code == 'ALW').mapped('total'))
        ded = sum(lines.filtered(lambda l: l.category_id.code == 'DED').mapped('total'))
        net_line[0].amount = basic + alw - abs(ded)

    @api.model_create_multi
    def create(self, vals_list):
        for values in vals_list:
            if 'employee_id' not in values or 'contract_id' not in values:
                payslip = self.env['hr.payslip'].browse(values.get('slip_id'))
                values['employee_id'] = values.get('employee_id') or payslip.employee_id.id
                values['contract_id'] = values.get('contract_id') or payslip.contract_id and payslip.contract_id.id
                if not values['contract_id']:
                    raise UserError(_('You must set a contract to create a payslip line.'))
        return super(HrPayslipLine, self).create(vals_list)


class HrPayslipWorkedDays(models.Model):
    _name = 'hr.payslip.worked_days'
    _description = 'Payslip Worked Days'
    _order = 'payslip_id, sequence'

    name = fields.Char(string='Description', required=True)
    payslip_id = fields.Many2one('hr.payslip', string='Pay Slip', required=True, ondelete='cascade', index=True)
    sequence = fields.Integer(required=True, index=True, default=10)
    code = fields.Char(required=True, help="The code that can be used in the salary rules")
    number_of_days = fields.Float(string='Number of Days')
    number_of_hours = fields.Float(string='Number of Hours')
    contract_id = fields.Many2one('hr.contract', string='Contract', required=True,
        help="The contract for which applied this input")


class HrPayslipInput(models.Model):
    _name = 'hr.payslip.input'
    _description = 'Payslip Input'
    _order = 'payslip_id, sequence'

    name = fields.Char(string='Description', required=True)
    payslip_id = fields.Many2one('hr.payslip', string='Pay Slip', required=True, ondelete='cascade', index=True)
    sequence = fields.Integer(required=True, index=True, default=10)
    code = fields.Char(required=True, help="The code that can be used in the salary rules")
    amount = fields.Float(help="It is used in computation. For e.g. A rule for sales having "
                               "1% commission of basic salary for per product can defined in expression "
                               "like result = inputs.SALEURO.amount * contract.wage*0.01.")
    contract_id = fields.Many2one('hr.contract', string='Contract', required=True,
        help="The contract for which applied this input")
    is_deduction = fields.Boolean(string='Is Deduction',
        help="Enter the amount as a positive value. When checked, this input is treated as an "
             "ad-hoc payslip deduction (e.g. Loan Deduction, Professional Tax) and is automatically "
             "subtracted from the Net Salary by the 'Additional Deductions' salary rule - no need to "
             "enter it as a negative number.")


class HrPayslipRun(models.Model):
    _name = 'hr.payslip.run'
    _description = 'Payslip Batches'

    name = fields.Char(required=True)
    slip_ids = fields.One2many('hr.payslip', 'payslip_run_id', string='Payslips')
    state = fields.Selection([
        ('draft', 'Draft'),
        ('done', 'Done'),
        ('close', 'Close'),
    ], string='Status', index=True, readonly=True, copy=False, default='draft')
    date_start = fields.Date(
        string='Date From', required=True,
        default=lambda self: current_leave_month_bounds()[0]
    )
    date_end = fields.Date(
        string='Date To', required=True,
        default=lambda self: current_leave_month_bounds()[1]
    )
    credit_note = fields.Boolean(
        string='Credit Note',
        help="If its checked, indicates that all payslips generated from here are refund payslips."
    )

    def draft_payslip_run(self):
        return self.write({'state': 'draft'})

    def close_payslip_run(self):
        return self.write({'state': 'close'})

    def done_payslip_run(self):
        """Mark payslips as done and email each employee that the payslip is available (no PDF attached)."""
        Mail = self.env['mail.mail']
        Attachment = self.env['ir.attachment']
        ReportRef = 'om_hr_payroll.report_payslip'  # The XML ID of your payslip PDF report

        for payslip in self.slip_ids:
            payslip.action_payslip_done()

            employee = payslip.employee_id
            email = employee.work_email

            if not email:
                continue  # Skip if no email

            # No payslip PDF attached and no salary figure in the email (2026-11-25):
            # the employee opens Payslip > My Payslips in Odoo.

            # Email body
            body_html = f"""
                <p>Dear {employee.name},</p>
                <p>Your payslip for the period <strong>{payslip.date_from.strftime('%Y-%m-%d')}</strong>
                to <strong>{payslip.date_to.strftime('%Y-%m-%d')}</strong> is now available.</p>
                <p><strong>Reference:</strong> {payslip.number}</p>
                <p>For your privacy it is not attached to this email: open Payslip &gt; My Payslips in Odoo to view or download it.</p>
                <br/>
                <p>Regards,<br/>
                HR Department</p>
            """

            # Create and send the email
            mail = Mail.create({
                'subject': f"Payslip - {payslip.date_from.strftime('%b %Y')}",
                'body_html': body_html,
                'email_to': email,
                'email_from': payslip.company_id.email or 'no-reply@yourcompany.com',
                'auto_delete': True,
            })

            mail.send()

        return self.write({'state': 'done'})

    def unlink(self):
        for rec in self:
            if rec.state == 'done':
                raise ValidationError(_('You Cannot Delete Done Payslips Batches'))
        return super(HrPayslipRun, self).unlink()

    def action_export_payslips_xlsx(self):
        self.ensure_one()
        payslips = self.slip_ids

        output = BytesIO()
        workbook = xlsxwriter.Workbook(output, {'in_memory': True})
        header_format = workbook.add_format({'bold': True, 'bg_color': '#DCE6F1'})
        bold = workbook.add_format({'bold': True})

        for slip in payslips:
            sheet_name = (slip.number or slip.name or 'Payslip')[:31]  # Excel sheet name limit
            sheet = workbook.add_worksheet(sheet_name)

            row = 0

            # Payslip Header
            sheet.write(row, 0, 'Employee Name', bold)
            sheet.write(row, 1, slip.employee_id.name or '')
            row += 1

            sheet.write(row, 0, 'Job Title', bold)
            sheet.write(row, 1, slip.employee_id.job_id.name or '')
            row += 1

            sheet.write(row, 0, 'Email', bold)
            sheet.write(row, 1, slip.employee_id.work_email or '')
            row += 1

            sheet.write(row, 0, 'ID Number', bold)
            sheet.write(row, 1, slip.employee_id.identification_id or '')
            row += 1

            sheet.write(row, 0, 'Bank Account', bold)
            sheet.write(row, 1, slip.employee_id.bank_account_id.acc_number or '')
            row += 1

            sheet.write(row, 0, 'Date From', bold)
            sheet.write(row, 1, slip.date_from.strftime('%Y-%m-%d') if slip.date_from else '')
            row += 1

            sheet.write(row, 0, 'Date To', bold)
            sheet.write(row, 1, slip.date_to.strftime('%Y-%m-%d') if slip.date_to else '')
            row += 2

            # Payslip Lines Table
            sheet.write(row, 0, 'Code', header_format)
            sheet.write(row, 1, 'Name', header_format)
            sheet.write(row, 2, 'Amount', header_format)
            sheet.write(row, 3, 'Total', header_format)
            row += 1

            for line in slip.line_ids.filtered(lambda l: l.appears_on_payslip):
                sheet.write(row, 0, line.code)
                sheet.write(row, 1, line.name)
                sheet.write(row, 2, line.amount)
                sheet.write(row, 3, line.total)
                row += 1

            row += 2
            sheet.write(row, 0, "Worked Day Lines", bold)
            row += 1

            # Worked Days Header
            sheet.write(row, 0, 'Name', header_format)
            sheet.write(row, 1, 'Code', header_format)
            sheet.write(row, 2, 'Days', header_format)
            sheet.write(row, 3, 'Hours', header_format)
            row += 1

            # Compute worked days using your provided method
            worked_days = self._compute_worked_days_for_contracts(slip.contract_id, slip.date_from, slip.date_to)
            for wd in worked_days:
                sheet.write(row, 0, wd.get('name'))
                sheet.write(row, 1, wd.get('code'))
                sheet.write(row, 2, wd.get('number_of_days'))
                sheet.write(row, 3, wd.get('number_of_hours'))
                row += 1

        workbook.close()
        output.seek(0)
        file_data = output.read()
        output.close()

        filename = f"Payslip_Batch_{self.name.replace(' ', '_')}.xlsx"
        attachment = self.env['ir.attachment'].create({
            'name': filename,
            'type': 'binary',
            'datas': base64.b64encode(file_data),
            'res_model': self._name,
            'res_id': self.id,
            'mimetype': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        })

        download_url = f'/web/content/{attachment.id}?download=true'

        return {
            "type": "ir.actions.act_url",
            "url": download_url,
            "target": "new",
        }

    def _compute_worked_days_for_contracts(self, contract, date_from, date_to):
        """Same worked days as the payslip itself (get_worked_day_lines), so the
        batch export can never count leave differently from the payslips."""
        return self.get_worked_day_lines(contract, date_from, date_to)

    def export_payslip_to_excel_kgrn_ca_llc(self):
        # Create a new Excel workbook and add a worksheet
        output = BytesIO()
        workbook = xlsxwriter.Workbook(output, {'in_memory': True})
        worksheet = workbook.add_worksheet("Payslip Batch")
        
        # Format for text and cells
        bold_format = workbook.add_format({'bold': True})
        number_format = workbook.add_format({'num_format': '0.00'})
        
        # Define columns for the sheet (11 columns in total)
        columns = [
            "EDR",  # First Column
            "Employee ID",  # Second Column
            "Bank Route Number",  # Third Column
            "Bank IBAN Number",  # Fourth Column
            "Date From",  # Fifth Column
            "Date To",  # Sixth Column
            "Number of Days",  # Seventh Column
            "Total Amount",  # Eighth Column
            "Empty",  # Ninth Column
            "0",  # Tenth Column
            "Employee Name"  # Eleventh Column
        ]
        
        # Write columns headers
        for col_num, column in enumerate(columns):
            worksheet.write(0, col_num, column, bold_format)
        
        row = 0  # Starting row for data
        
        # Loop over all payslips in the payslip batch
        for payslip in self.slip_ids:
            # Check if employee's contract is for company_id == 1
            if payslip.employee_id.contract_id.company_id.id == 1 and not payslip.employee_id.direct_bank:
                employee = payslip.employee_id

                # First Column - "EDR"
                worksheet.write(row, 0, "EDR")
                
                # Second Column - Employee ID (labour_number)
                worksheet.write(row, 1, employee.labour_number)
                
                # Third Column - Bank Route Number
                worksheet.write(row, 2, employee.bank_route_number)
                
                # Fourth Column - Bank IBAN Number
                worksheet.write(row, 3, employee.bank_iban_number)
                
                # Fifth Column - Date From
                worksheet.write(row, 4, str(payslip.date_from))
                
                # Sixth Column - Date To
                worksheet.write(row, 5, str(payslip.date_to))
                
                # Seventh Column - Number of Days
                days_between = (payslip.date_to - payslip.date_from).days + 1
                worksheet.write(row, 6, days_between)
                
                # Eighth Column - Sum of line amounts (total of payslip lines)
                total_amount = sum(line.total for line in payslip.line_ids)
                worksheet.write(row, 7, total_amount, number_format)
                
                # Ninth Column - Empty
                worksheet.write(row, 8, "")
                
                # Tenth Column - "0"
                worksheet.write(row, 9, 0)
                
                # Eleventh Column - Employee Name (in uppercase)
                worksheet.write(row, 10, employee.name.upper())
                
                row += 1  # Move to the next row
        
        # Close the workbook
        workbook.close()

        # Get the file content from the BytesIO stream
        file_content = output.getvalue()
        
        # Encode the file content in base64
        encoded_file_content = base64.b64encode(file_content).decode('utf-8')

        # Create an attachment with the base64-encoded file content
        attachment = self.env['ir.attachment'].create({
            'name': 'KGRN_CA_LLC_Payslip.xlsx',
            'type': 'binary',
            'datas': encoded_file_content,
            'mimetype': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        })
        
        # Return the URL for downloading the file
        return {
            'type': 'ir.actions.act_url',
            'url': f'/web/content/{attachment.id}?download=true',
            'target': 'new',
        }

    def export_payslip_to_excel_avere_llc(self):
        # Create a new Excel workbook and add a worksheet
        output = BytesIO()
        workbook = xlsxwriter.Workbook(output, {'in_memory': True})
        worksheet = workbook.add_worksheet("Payslip Batch")
        
        # Format for text and cells
        bold_format = workbook.add_format({'bold': True})
        number_format = workbook.add_format({'num_format': '0.00'})
        
        # Define columns for the sheet (11 columns in total)
        columns = [
            "EDR",  # First Column
            "Labour Name",  # Second Column
            "Bank Route Number",  # Third Column
            "Bank IBAN Number",  # Fourth Column
            "Date From",  # Fifth Column
            "Date To",  # Sixth Column
            "Number of Days",  # Seventh Column
            "Total Amount",  # Eighth Column
            "Empty",  # Ninth Column
            "0",  # Tenth Column
            "Employee Name",  # Eleventh Column
        ]
        
        # Write columns headers
        for col_num, column in enumerate(columns):
            worksheet.write(0, col_num, column, bold_format)
        
        row = 0  # Starting row for data (row 0 is for headers)
        
        # Loop over all payslips in the payslip batch
        for payslip in self.slip_ids:
            # Check if employee's contract is for company_id == 14 (Avere LLC specific)
            if payslip.employee_id.contract_id.company_id.id == 14 and not payslip.employee_id.direct_bank:
                employee = payslip.employee_id

                # First Column - "EDR"
                worksheet.write(row, 0, "EDR")
                
                # Second Column - Labour Name (Employee's full name)
                worksheet.write(row, 1, employee.labour_number)
                
                # Third Column - Bank Route Number
                worksheet.write(row, 2, employee.bank_route_number)
                
                # Fourth Column - Bank IBAN Number
                worksheet.write(row, 3, employee.bank_iban_number)
                
                # Fifth Column - Date From
                worksheet.write(row, 4, str(payslip.date_from))
                
                # Sixth Column - Date To
                worksheet.write(row, 5, str(payslip.date_to))
                
                # Seventh Column - Number of Days (difference between Date To and Date From)
                days_between = (payslip.date_to - payslip.date_from).days + 1
                worksheet.write(row, 6, days_between)
                
                # Eighth Column - Total amount (sum of all lines for the payslip)
                total_amount = sum(line.total for line in payslip.line_ids)
                worksheet.write(row, 7, total_amount, number_format)
                
                # Ninth Column - Empty (Leave it blank)
                worksheet.write(row, 8, "")
                
                # Tenth Column - 0
                worksheet.write(row, 9, 0)
                
                # Eleventh Column - Employee Name (Uppercase)
                worksheet.write(row, 10, employee.name.upper())
                
                row += 1  # Move to the next row
        
        # Close the workbook
        workbook.close()

        # Get the file content from the BytesIO stream
        file_content = output.getvalue()
        
        # Encode the file content in base64
        encoded_file_content = base64.b64encode(file_content).decode('utf-8')

        # Create an attachment with the base64-encoded file content
        attachment = self.env['ir.attachment'].create({
            'name': 'Avere_LLC_Payslip.xlsx',
            'type': 'binary',
            'datas': encoded_file_content,
            'mimetype': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        })
        
        # Return the URL for downloading the file
        return {
            'type': 'ir.actions.act_url',
            'url': f'/web/content/{attachment.id}?download=true',
            'target': 'new',
        }

    def export_payslip_to_excel_kgrn_ca_rak(self):
        # Create a new Excel workbook and add a worksheet
        output = BytesIO()
        workbook = xlsxwriter.Workbook(output, {'in_memory': True})
        worksheet = workbook.add_worksheet("Payslip Batch")
        
        # Format for text and cells
        bold_format = workbook.add_format({'bold': True})
        number_format = workbook.add_format({'num_format': '0.00'})
        
        # Define columns for the sheet (11 columns in total)
        columns = [
            "EDR",  # First Column
            "Labour Name",  # Second Column
            "Bank Route Number",  # Third Column
            "Bank IBAN Number",  # Fourth Column
            "Date From",  # Fifth Column
            "Date To",  # Sixth Column
            "Number of Days",  # Seventh Column
            "Total Amount",  # Eighth Column
            "Empty",  # Ninth Column
            "0",  # Tenth Column
            "Employee Name",  # Eleventh Column
        ]
        
        # Write columns headers
        for col_num, column in enumerate(columns):
            worksheet.write(0, col_num, column, bold_format)
        
        row = 0  # Starting row for data (row 0 is for headers)
        
        # Loop over all payslips in the payslip batch
        for payslip in self.slip_ids:
            if payslip.employee_id.contract_id.company_id.id == 9 and not payslip.employee_id.direct_bank:
                employee = payslip.employee_id

                # First Column - "EDR"
                worksheet.write(row, 0, "EDR")
                
                # Second Column - Labour Name (Employee's full name)
                worksheet.write(row, 1, employee.labour_number)
                
                # Third Column - Bank Route Number
                worksheet.write(row, 2, employee.bank_route_number)
                
                # Fourth Column - Bank IBAN Number
                worksheet.write(row, 3, employee.bank_iban_number)
                
                # Fifth Column - Date From
                worksheet.write(row, 4, str(payslip.date_from))
                
                # Sixth Column - Date To
                worksheet.write(row, 5, str(payslip.date_to))
                
                # Seventh Column - Number of Days (difference between Date To and Date From)
                days_between = (payslip.date_to - payslip.date_from).days + 1
                worksheet.write(row, 6, days_between)
                
                # Eighth Column - Total amount (sum of all lines for the payslip)
                total_amount = sum(line.total for line in payslip.line_ids)
                worksheet.write(row, 7, total_amount, number_format)
                
                # Ninth Column - Empty (Leave it blank)
                worksheet.write(row, 8, "")
                
                # Tenth Column - 0
                worksheet.write(row, 9, 0)
                
                # Eleventh Column - Employee Name (Uppercase)
                worksheet.write(row, 10, employee.name.upper())
                
                row += 1  # Move to the next row
        
        # Close the workbook
        workbook.close()

        # Get the file content from the BytesIO stream
        file_content = output.getvalue()
        
        # Encode the file content in base64
        encoded_file_content = base64.b64encode(file_content).decode('utf-8')

        # Create an attachment with the base64-encoded file content
        attachment = self.env['ir.attachment'].create({
            'name': 'KGRN_RAK_Payslip.xlsx',
            'type': 'binary',
            'datas': encoded_file_content,
            'mimetype': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        })
        
        # Return the URL for downloading the file
        return {
            'type': 'ir.actions.act_url',
            'url': f'/web/content/{attachment.id}?download=true',
            'target': 'new',
        }

    def export_payslip_to_excel_abstract(self):
        # Create a new Excel workbook and add a worksheet
        output = BytesIO()
        workbook = xlsxwriter.Workbook(output, {'in_memory': True})
        worksheet = workbook.add_worksheet("Payslip Batch")
        
        # Format for text and cells
        bold_format = workbook.add_format({'bold': True})
        number_format = workbook.add_format({'num_format': '0.00'})
        
        # Define columns for the sheet (11 columns in total)
        columns = [
            "EDR",  # First Column
            "Labour Name",  # Second Column
            "Bank Route Number",  # Third Column
            "Bank IBAN Number",  # Fourth Column
            "Date From",  # Fifth Column
            "Date To",  # Sixth Column
            "Number of Days",  # Seventh Column
            "Total Amount",  # Eighth Column
            "Empty",  # Ninth Column
            "0",  # Tenth Column
            "Employee Name",  # Eleventh Column
        ]
        
        # Write columns headers
        for col_num, column in enumerate(columns):
            worksheet.write(0, col_num, column, bold_format)
        
        row = 0  # Starting row for data (row 0 is for headers)
        
        # Loop over all payslips in the payslip batch
        for payslip in self.slip_ids:
            # Check if employee's contract is for company_id == 14 (Avere LLC specific)
            if payslip.employee_id.contract_id.company_id.id == 3 and not payslip.employee_id.direct_bank:
                employee = payslip.employee_id

                # First Column - "EDR"
                worksheet.write(row, 0, "EDR")
                
                # Second Column - Labour Name (Employee's full name)
                worksheet.write(row, 1, employee.labour_number)
                
                # Third Column - Bank Route Number
                worksheet.write(row, 2, employee.bank_route_number)
                
                # Fourth Column - Bank IBAN Number
                worksheet.write(row, 3, employee.bank_iban_number)
                
                # Fifth Column - Date From
                worksheet.write(row, 4, str(payslip.date_from))
                
                # Sixth Column - Date To
                worksheet.write(row, 5, str(payslip.date_to))
                
                # Seventh Column - Number of Days (difference between Date To and Date From)
                days_between = (payslip.date_to - payslip.date_from).days + 1
                worksheet.write(row, 6, days_between)
                
                # Eighth Column - Total amount (sum of all lines for the payslip)
                total_amount = sum(line.total for line in payslip.line_ids)
                worksheet.write(row, 7, total_amount, number_format)
                
                # Ninth Column - Empty (Leave it blank)
                worksheet.write(row, 8, "")
                
                # Tenth Column - 0
                worksheet.write(row, 9, 0)
                
                # Eleventh Column - Employee Name (Uppercase)
                worksheet.write(row, 10, employee.name.upper())
                
                row += 1  # Move to the next row
        
        # Close the workbook
        workbook.close()

        # Get the file content from the BytesIO stream
        file_content = output.getvalue()
        
        # Encode the file content in base64
        encoded_file_content = base64.b64encode(file_content).decode('utf-8')

        # Create an attachment with the base64-encoded file content
        attachment = self.env['ir.attachment'].create({
            'name': 'Abstract_Payslip.xlsx',
            'type': 'binary',
            'datas': encoded_file_content,
            'mimetype': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        })

        # Return the URL for downloading the file
        return {
            'type': 'ir.actions.act_url',
            'url': f'/web/content/{attachment.id}?download=true',
            'target': 'new',
        }

    def _build_country_payroll_xlsx(self, country_for_leave, label, statutory_columns=False):
        """Consolidated Gross/Deductions/Net payroll summary for one country ('dubai' or
        'india'), built entirely from already-processed hr.payslip.line values (the same
        values shown on the payslip and used in payroll calculation) - nothing here is
        recalculated. `employee.country_for_leave` is the existing field also used by the
        EPF/ESI/PT salary rules, so no duplicate employee field is introduced.
        """
        self.ensure_one()
        payslips = self.slip_ids.filtered(lambda s: s.employee_id.country_for_leave == country_for_leave)

        output = BytesIO()
        workbook = xlsxwriter.Workbook(output, {'in_memory': True})
        sheet = workbook.add_worksheet(f"{label} Payroll"[:31])

        header_format = workbook.add_format({'bold': True, 'bg_color': '#DCE6F1', 'border': 1})
        bold_format = workbook.add_format({'bold': True})
        number_format = workbook.add_format({'num_format': '#,##0.00'})
        bold_number_format = workbook.add_format({'bold': True, 'num_format': '#,##0.00'})

        headers = [
            'Employee Name', 'Employee ID', 'Department', 'Designation',
            'Basic Salary', 'Allowances', 'Gross Salary',
            'LOP / Absence Deduction', 'Other Deductions', 'Total Deductions', 'Net Salary',
        ]
        if statutory_columns:
            headers += ['EPF', 'ESI', 'PT']
        for col, title in enumerate(headers):
            sheet.write(0, col, title, header_format)

        totals = {col: 0.0 for col in range(4, len(headers))}
        row = 1
        for payslip in payslips:
            employee = payslip.employee_id
            # Loss of Pay is a deduction (already inside the DED total). LATE_LOGIN_DED no
            # longer runs on new payslips (folded into LOP itself), but older payslips
            # still carry it as a separate line, so keep summing both here.
            ded_lines = payslip.line_ids.filtered(lambda l: l.category_id.code == 'DED')
            total_deductions = abs(sum(ded_lines.mapped('total')))
            lop = abs(payslip.get_salary_line_total('LOP')) + abs(payslip.get_salary_line_total('LATE_LOGIN_DED')) \
                + abs(payslip.get_salary_line_total('SICK_HALF_PAY'))
            allowances = sum(payslip.line_ids.filtered(lambda l: l.category_id.code == 'ALW').mapped('total'))

            values = [
                employee.name or '',
                employee.employee_no or '',
                employee.department_id.name or '',
                employee.job_title or '',
                payslip.get_salary_line_total('BASIC'),
                allowances,
                payslip.get_salary_line_total('GROSS'),
                lop,
                total_deductions - lop,
                total_deductions,
                payslip.get_salary_line_total('NET'),
            ]
            if statutory_columns:
                values += [
                    abs(payslip.get_salary_line_total('EPF')),
                    abs(payslip.get_salary_line_total('ESI')),
                    abs(payslip.get_salary_line_total('PT')),
                ]

            for col, value in enumerate(values):
                if col < 4:
                    sheet.write(row, col, value)
                else:
                    sheet.write(row, col, value, number_format)
                    totals[col] += value
            row += 1

        sheet.write(row, 3, 'TOTAL', bold_format)
        for col in range(4, len(headers)):
            sheet.write(row, col, totals[col], bold_number_format)

        sheet.set_column(0, 0, 24)
        sheet.set_column(1, 3, 16)
        sheet.set_column(4, len(headers) - 1, 16)

        workbook.close()
        output.seek(0)
        file_data = output.read()
        output.close()

        period_label = self.date_start.strftime('%B_%Y') if self.date_start else fields.Date.today().strftime('%B_%Y')
        filename = f"{label}_Payroll_{period_label}.xlsx"
        attachment = self.env['ir.attachment'].create({
            'name': filename,
            'type': 'binary',
            'datas': base64.b64encode(file_data),
            'res_model': self._name,
            'res_id': self.id,
            'mimetype': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        })
        return {
            'type': 'ir.actions.act_url',
            'url': f'/web/content/{attachment.id}?download=true&filename={filename}',
            'target': 'new',
        }

    def export_uae_payroll_xlsx(self):
        self.ensure_one()
        return self._build_country_payroll_xlsx('dubai', 'UAE')

    def export_india_payroll_xlsx(self):
        self.ensure_one()
        return self._build_country_payroll_xlsx('india', 'India', statutory_columns=True)

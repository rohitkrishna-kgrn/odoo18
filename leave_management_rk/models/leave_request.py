from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .leave_period import (
    leave_month_anchor,
    leave_month_bounds,
    leave_month_label as format_leave_month,
    shift_leave_month,
)

ACTIVE_REQUEST_STATES = ('waiting_manager', 'manager_approved', 'approved')
COUNTRY_LABELS = {'india': 'India', 'dubai': 'Dubai (UAE)'}

# UAE sick leave pay (client requirement 2026-11-30): within a leave year
# (the January leave month opening on 26 Dec to the December one closing on
# 25 Dec - the year the Dubai sick pools reset on), an employee's approved
# Sick Leave days are counted in date order across every request: days 1-15
# are paid in full, days 16-45 at half pay, days beyond 45 follow the policy
# set in Payroll > Settings. The limits are the Annual Entitlement of the
# 'Sick Leave - Full Pay' (15) and 'Sick Leave - Half Pay' (30) types. Which
# of the two types the employee picked only decides which balance is drawn;
# it no longer decides the pay. Requests a Dubai employee filed on the plain
# 'Sick Leave' type before the two types existed count too.
SICK_TIERS = ('full', 'half', 'beyond')


class LeaveRequest(models.Model):
    _name = 'leave.request'
    _description = 'Leave Request'
    _order = 'id desc'
    _inherit = ['mail.thread', 'mail.activity.mixin']

    user_id = fields.Many2one('res.users', string='User', default=lambda self: self.env.user, required=True)
    employee_country = fields.Selection(
        related='user_id.country', store=True, string='Country',
        help="India/Dubai category of the employee this request belongs to — "
             "drives which leave types are selectable.")
    leave_type_id = fields.Many2one('leave.type', string='Leave Type', required=True)
    probation_blocked_type_ids = fields.Many2many(
        'leave.type', string='Not Available During Probation', compute='_compute_probation_blocked_type_ids',
        help="Leave types this employee cannot request while In Probation (Casual Leave and Sick Leave).")
    is_half_day = fields.Boolean(string='Half Day')
    start_date = fields.Date(string='Start Date / Date', required=True)
    end_date = fields.Date(string='End Date')
    days_requested = fields.Float(string='Days Requested', compute='_compute_days_requested', store=True)
    hours_requested = fields.Float(string='Hours Requested')
    reason = fields.Text(string='Reason')
    applied_date = fields.Datetime(string='Applied Date', readonly=True)
    dha_certificate = fields.Binary(string='Upload DHA Sick Leave Certificate')
    dha_certificate_filename = fields.Char(string='DHA Certificate Filename')
    is_dubai_sick_leave = fields.Boolean(
        compute='_compute_is_dubai_sick_leave', store=False
    )
    is_dubai_sick_pool = fields.Boolean(
        compute='_compute_sick_pay_split', store=False,
        help="Dubai employee on one of the Full Pay / Half Pay Sick Leave types.")
    sick_full_pay_days = fields.Float(
        string='Full Pay Days', compute='_compute_sick_pay_split', store=False,
        help="Days of this request that fall in days 1-15 of the employee's approved Sick "
             "Leave for the leave year: paid in full.")
    sick_half_pay_days = fields.Float(
        string='Half Pay Days', compute='_compute_sick_pay_split', store=False,
        help="Days of this request that fall in days 16-45 of the employee's approved Sick "
             "Leave for the leave year: paid at half.")
    sick_beyond_days = fields.Float(
        string='Days Beyond Day 45', compute='_compute_sick_pay_split', store=False,
        help="Days of this request past day 45 of the leave year: paid as set in "
             "Payroll > Settings (Dubai Sick Leave beyond day 45).")
    manager_remarks = fields.Text(string='Manager Remarks')
    state = fields.Selection([
        ('draft', 'Draft'),
        ('waiting_manager', 'Waiting Manager Approval'),
        ('manager_approved', 'Manager Approved'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
        ('cancelled', 'Cancelled'),
    ], default='draft', string='Status', tracking=True)
    paid = fields.Boolean(string='Paid Leave')
    balance_deducted = fields.Boolean(string='Balance Deducted', default=False)
    lop_excess_days = fields.Float(
        string='Days Beyond Balance (LOP)', readonly=True, copy=False, tracking=True,
        help="Days of this request beyond the leave balance at approval: Loss of Pay in payroll "
             "(the last days of the request). Only when the country's weekly-off policy has "
             "'Leave Beyond Balance Becomes LOP' ticked.")
    excess_preview_days = fields.Float(
        string='Days Beyond Balance', compute='_compute_excess_preview', store=False,
        help="Days of this request the balance does not cover: they will be Loss of Pay.")
    available_balance = fields.Float(
        string="Available Balance (Days / Hrs)",
        compute='_compute_available_balance',
        store=False
    )
    is_permission_type = fields.Boolean(
        string='Is Permission',
        compute='_compute_is_permission_type',
        store=False
    )
    leave_month_label = fields.Char(
        string='Leave Month',
        compute='_compute_leave_month_label',
        store=False,
        help="The 26th-to-25th leave month(s) this request's dates fall in. "
             "Shows both when the request straddles the 26th."
    )

    @api.depends('user_id')
    def _compute_probation_blocked_type_ids(self):
        restricted = self.env['leave.type'].sudo().search([('probation_restricted', '=', True)])
        for rec in self:
            rec.probation_blocked_type_ids = restricted if rec.user_id and rec.user_id._leave_in_probation() \
                else self.env['leave.type']

    def _check_probation_leave_type(self):
        """An employee In Probation cannot have a Casual / Sick Leave request (any way it is made: the form,
        an import, the API); requests made before the status was set are left as they are."""
        for rec in self:
            lt = rec.leave_type_id
            if lt and lt.sudo().probation_restricted and rec.user_id and rec.user_id._leave_in_probation():
                raise ValidationError(_(
                    "%(user)s is In Probation: %(type)s cannot be requested until the probation is completed.",
                    user=rec.user_id.name, type=lt.name))

    @api.constrains('leave_type_id', 'user_id')
    def _constrain_probation_leave_type(self):
        self._check_probation_leave_type()

    @api.depends('employee_country', 'leave_type_id', 'days_requested')
    def _compute_is_dubai_sick_leave(self):
        for rec in self:
            rec.is_dubai_sick_leave = (
                rec.employee_country == 'dubai'
                and bool(rec.leave_type_id)
                and rec.leave_type_id.requires_dha_certificate
                and rec.days_requested >= 2
            )

    @api.depends('leave_type_id')
    def _compute_is_permission_type(self):
        for rec in self:
            rec.is_permission_type = bool(rec.leave_type_id and rec.leave_type_id.is_permission)

    def _balance_anchor(self):
        """The leave.balance row (by date) this request draws its balance
        from and is refunded to on reject/cancel - the single source of
        truth shared by _compute_available_balance, action_request's
        sufficiency check, and the approval wizard's deduction/restore.

        Dubai carries one running balance for the whole leave year, so it
        always uses the leave month currently in progress, regardless of
        this request's own start_date. India uses the leave month named
        after this request's own start_date, as before.
        """
        self.ensure_one()
        today = fields.Date.today()
        if self.employee_country == 'dubai' and not (
                self.leave_type_id and self.leave_type_id.is_permission):
            # Permission resets monthly for everyone, so like India it is
            # charged to the request's own leave month.
            return leave_month_anchor(today)
        return leave_month_anchor(self.start_date or today)

    def _projected_raw_balance(self, current_balance):
        """``current_balance`` carried forward to this request's own leave
        month, for a Dubai accruing type (Annual Leave).

        Dubai draws on one running balance (the leave month in progress, see
        _balance_anchor), but a request starting in a LATER leave month can
        use what will have accrued by then: +Monthly Accrual per month, capped
        at the entitlement, and a fresh start from zero when January opens
        (reset_at_year_end) - the same steps the monthly cron will take, so
        the figure shown is what will actually be there. Start dates in the
        current or an earlier month, and every other type, are unchanged.
        """
        self.ensure_one()
        lt = self.leave_type_id
        if not (self.start_date and self.employee_country == 'dubai'
                and lt.accrual_mode == 'accrue' and not lt.is_permission):
            return current_balance
        anchor = leave_month_anchor(fields.Date.today())
        target = leave_month_anchor(self.start_date)
        balance = current_balance
        while anchor < target:
            anchor = shift_leave_month(anchor, 1)
            Balance = self.env['leave.balance']
            if Balance._uses_doj_cycle(self.user_id, lt):
                if anchor == Balance._doj_cycle_start(self.user_id, anchor):
                    balance = lt.initial_balance  # DOJ anniversary reset
                # 2 days, 3 in even cycle months, never past 30 per cycle -
                # the same credit the monthly cron will add.
                balance += Balance._doj_cycle_month_credit(
                    lt, Balance._doj_cycle_months_elapsed(self.user_id, anchor))
                continue
            if anchor.month == 1 and lt.reset_at_year_end:
                balance = lt.initial_balance
            balance += lt.monthly_accrual_days
            if lt.cap_at_entitlement and lt.annual_entitlement:
                balance = min(balance, lt.annual_entitlement)
        return balance

    @api.depends('user_id', 'employee_country', 'leave_type_id', 'start_date', 'end_date',
                 'days_requested', 'hours_requested', 'state', 'balance_deducted')
    def _compute_available_balance(self):
        """Always reads leave.balance fresh (store=False, no caching) so a
        balance corrected via the Employee Leave Balance wizard is reflected
        the next time this computes - immediately on the same request if the
        user_id/leave_type_id/start_date it depends on change, or on the next
        time a new leave request form is opened.

        Shows the NET balance after this request - the underlying
        leave.balance row minus what this request asks for (days, or hours
        for a permission type) - so the figure already reads 30 - 2 = 28
        while the request is still moving through the approval pipeline,
        not just after the approval wizard actually deducts it. Once
        balance_deducted is true the leave.balance row itself already holds
        the post-deduction figure (see LeaveApprovalWizard.action_approve),
        so it's shown as-is rather than subtracted a second time. Rejected
        and cancelled requests never had (or kept) a deduction, so they show
        the raw balance too.

        See _balance_anchor for which leave month/year this resolves to per
        country - the same anchor the wizard's save, the submission-time
        sufficiency check, and the approval wizard's deduction/restore all
        use, so this figure is never out of step with what actually gets
        enforced or corrected elsewhere.
        """
        LeaveBalance = self.env['leave.balance']
        for rec in self:
            rec.available_balance = 0.0
            if not rec.user_id or not rec.leave_type_id:
                continue
            first_of_month = rec._balance_anchor()
            balance_record = LeaveBalance.search([
                ('user_id', '=', rec.user_id.id),
                ('leave_type_id', '=', rec.leave_type_id.id),
                ('date', '=', first_of_month),
            ], limit=1)
            raw_balance = balance_record.balance if balance_record else 0.0
            if not balance_record and rec.leave_type_id.is_permission:
                raw_balance = LeaveBalance._get_permission_balance(
                    rec.user_id, rec.leave_type_id, first_of_month)
            if rec.balance_deducted or rec.state in ('rejected', 'cancelled'):
                rec.available_balance = raw_balance
            else:
                requested = rec.hours_requested if rec.leave_type_id.is_permission else rec.days_requested
                rec.available_balance = rec._projected_raw_balance(raw_balance) - requested

    def _excess_to_lop_allowed(self):
        """Leave beyond the balance may become Loss of Pay for this request: the country's
        policy allows it, and the type is not Permission, Loss of Pay or Dubai Sick Leave
        (sick days beyond the balance are paid by the sick-leave tiers instead)."""
        self.ensure_one()
        lt = self.leave_type_id
        if not lt or lt.is_permission:
            return False
        if lt == self.env.ref('leave_management_rk.leave_type_lop', raise_if_not_found=False):
            return False
        if self.employee_country == 'dubai' and lt in self._dubai_sick_leave_types():
            return False
        policy = self.env['leave.weekoff.policy']._for_country(self.employee_country)
        return bool(policy and policy.excess_leave_to_lop)

    @api.depends('available_balance', 'state', 'lop_excess_days')
    def _compute_excess_preview(self):
        for rec in self:
            if rec.lop_excess_days:
                rec.excess_preview_days = rec.lop_excess_days
            elif rec.state in ('draft', 'waiting_manager', 'manager_approved') and rec.leave_type_id \
                    and not rec.balance_deducted and rec._excess_to_lop_allowed():
                rec.excess_preview_days = max(-rec.available_balance, 0.0)
            else:
                rec.excess_preview_days = 0.0

    @api.model
    def _day_map(self, user, date_from, date_to):
        """{date: {'paid', 'unpaid', 'name'}} of ``user``'s approved leave (Permission
        excluded) between two dates, at most one day a day. Unpaid = the Loss of Pay type,
        or the last days of a request that went beyond the balance (lop_excess_days)."""
        date_from, date_to = fields.Date.to_date(date_from), fields.Date.to_date(date_to)
        lop_type = self.env.ref('leave_management_rk.leave_type_lop', raise_if_not_found=False)
        requests = self.sudo().search([
            ('user_id', '=', user.id),
            ('state', '=', 'approved'),
            ('leave_type_id.is_permission', '=', False),
            ('start_date', '<=', date_to),
            '|', ('end_date', '>=', date_from),
            '&', ('end_date', '=', False), ('start_date', '>=', date_from),
        ], order='start_date')
        result = {}
        for req in requests:
            for day, paid, unpaid in req._paid_unpaid_units(lop_type):
                if not (date_from <= day <= date_to):
                    continue
                cur = result.setdefault(day, {'paid': 0.0, 'unpaid': 0.0, 'name': req.leave_type_id.name})
                room = max(1.0 - cur['paid'] - cur['unpaid'], 0.0)
                unpaid = min(unpaid, room)
                paid = min(paid, room - unpaid)
                cur['unpaid'] += unpaid
                cur['paid'] += paid
        # rejected leave the employee did not attend: Loss of Pay (policy switch)
        taken = {d: v['paid'] + v['unpaid'] for d, v in result.items()}
        for _req, day, days in self._refused_absent_units(user, date_from, date_to, taken=taken):
            cur = result.setdefault(day, {'paid': 0.0, 'unpaid': 0.0, 'name': 'Rejected leave - not attended'})
            cur['unpaid'] += days
        return result

    @api.model
    def _refused_absent_units(self, user, date_from, date_to, taken=None, untracked=None):
        """[(request, date, days)] of ``user``'s REJECTED leave (Permission excluded) between two
        dates that the employee did not attend: Loss of Pay when the country's weekly-off policy
        has 'Refused Leave Not Attended Becomes LOP'. Weekly offs and public holidays are never
        counted, nor days with a check-in, nor what approved leave already covers (``taken`` =
        {date: days}, at most 1 a day). Only leave months in which the employee has any check-in
        count: with no attendance recorded at all that month nobody can tell whether they came in,
        so those days are appended to ``untracked`` [(request, date, days)] instead."""
        result = []
        if not user:
            return result
        Policy = self.env['leave.weekoff.policy'].sudo()
        policy = Policy._for_country(user.country)
        if not policy or not policy.refused_leave_lop:
            return result
        date_from, date_to = fields.Date.to_date(date_from), fields.Date.to_date(date_to)
        refused = self.sudo().search([
            ('user_id', '=', user.id),
            ('state', '=', 'rejected'),
            ('leave_type_id.is_permission', '=', False),
            ('start_date', '<=', date_to),
            '|', ('end_date', '>=', date_from),
            '&', ('end_date', '=', False), ('start_date', '>=', date_from),
        ], order='start_date, id')
        if not refused:
            return result
        from .weekly_off import WEEKLY_OFF_DAYS
        off = set(WEEKLY_OFF_DAYS.get(policy.weekly_off, (6,)))
        holidays = set(policy._holiday_dates(date_from, date_to))
        employee = self.env['hr.employee'].sudo().with_context(active_test=False).search(
            [('user_id', '=', user.id)], limit=1)
        # attendance of the whole leave months touched, to know which months were recorded
        month_start = leave_month_bounds(leave_month_anchor(date_from))[0]
        month_end = leave_month_bounds(leave_month_anchor(date_to))[1]
        attended = policy._attended_dates(employee, month_start, month_end)
        recorded = {leave_month_anchor(d) for d in attended}
        taken = dict(taken or {})
        for req in refused:
            amount = 0.5 if req.is_half_day else 1.0
            end = req.start_date if req.is_half_day else (req.end_date or req.start_date)
            d = max(req.start_date, date_from)
            while d <= min(end, date_to):
                day = d
                d += timedelta(days=1)
                if day.weekday() in off or day in holidays or day in attended:
                    continue
                days = min(amount, max(1.0 - taken.get(day, 0.0), 0.0))
                if days <= 0:
                    continue
                if leave_month_anchor(day) not in recorded:
                    if untracked is not None:
                        untracked.append((req, day, days))
                    continue
                taken[day] = taken.get(day, 0.0) + days
                result.append((req, day, days))
        return result

    def _paid_unpaid_units(self, lop_type=None):
        """[(date, paid, unpaid)] of this request, calendar days (the way the balance is
        charged). The last lop_excess_days of the request are unpaid."""
        self.ensure_one()
        if lop_type is None:
            lop_type = self.env.ref('leave_management_rk.leave_type_lop', raise_if_not_found=False)
        if not self.start_date:
            return []
        amount = 0.5 if self.is_half_day else 1.0
        end = self.start_date if self.is_half_day else (self.end_date or self.start_date)
        days = []
        d = self.start_date
        while d <= end:
            days.append(d)
            d += timedelta(days=1)
        if lop_type and self.leave_type_id == lop_type:
            return [(d, 0.0, amount) for d in days]
        excess = max(self.lop_excess_days or 0.0, 0.0)
        units = []
        for d in reversed(days):
            unpaid = min(amount, excess)
            excess -= unpaid
            units.append((d, amount - unpaid, unpaid))
        return list(reversed(units))

    @api.depends('start_date', 'end_date')
    def _compute_leave_month_label(self):
        """Which 26th-to-25th leave month(s) [start_date, end_date] falls in.

        A request entirely inside one period (e.g. 23-25 Jun, both inside the
        26 May-25 Jun "June" period) shows just that period. A request that
        crosses the 26th (e.g. 23-28 Jun, spilling into the 26 Jun-25 Jul
        "July" period) shows every period it touches, oldest first.

        Purely informational - which balance this request is actually
        charged against is a separate, country-specific decision made by
        _balance_anchor (India: the period of start_date; Dubai: whichever
        period is current), unaffected by this display.
        """
        for rec in self:
            rec.leave_month_label = ''
            if not rec.start_date:
                continue
            end = rec.end_date or rec.start_date
            start_anchor = leave_month_anchor(rec.start_date)
            end_anchor = leave_month_anchor(end)
            if end_anchor <= start_anchor:
                rec.leave_month_label = format_leave_month(start_anchor)
                continue
            labels = []
            anchor = start_anchor
            while anchor <= end_anchor:
                labels.append(format_leave_month(anchor))
                anchor = shift_leave_month(anchor, 1)
            rec.leave_month_label = ', '.join(labels)

    @api.depends('start_date', 'end_date', 'is_half_day', 'leave_type_id')
    def _compute_days_requested(self):
        for rec in self:
            if rec.leave_type_id and rec.leave_type_id.is_permission:
                rec.days_requested = 0.0
            elif rec.is_half_day:
                rec.days_requested = 0.5
            elif rec.start_date and rec.end_date:
                rec.days_requested = float((rec.end_date - rec.start_date).days + 1)
            else:
                rec.days_requested = 0.0

    @api.onchange('is_half_day', 'start_date')
    def _onchange_half_day(self):
        if self.is_half_day and self.start_date:
            self.end_date = self.start_date

    @api.onchange('leave_type_id')
    def _onchange_leave_type(self):
        if self.leave_type_id and not self.leave_type_id.is_permission:
            self.hours_requested = 0.0
        if self.leave_type_id and not self.leave_type_id.allows_half_day:
            self.is_half_day = False
        if self.leave_type_id and self.leave_type_id.is_permission:
            self.is_half_day = False

    def _get_employee_manager_user(self):
        employee = self.env['hr.employee'].search(
            [('user_id', '=', self.user_id.id)], limit=1
        )
        if employee and employee.parent_id and employee.parent_id.user_id:
            return employee.parent_id.user_id
        return False

    def action_request(self):
        self._check_probation_leave_type()
        for rec in self:
            if not rec.leave_type_id:
                raise UserError("Please select a Leave Type.")

            if rec.leave_type_id.country_scope and rec.leave_type_id.country_scope != rec.user_id.country:
                raise UserError(
                    f"{rec.leave_type_id.name} is only applicable to "
                    f"{COUNTRY_LABELS.get(rec.leave_type_id.country_scope, rec.leave_type_id.country_scope)} employees."
                )

            if not rec.reason or not rec.reason.strip():
                raise UserError("Please provide a Reason before submitting this leave request.")

            same_date_duplicate = self.search([
                ('id', '!=', rec.id),
                ('user_id', '=', rec.user_id.id),
                ('start_date', '=', rec.start_date),
                ('end_date', '=', rec.end_date),
                ('state', 'in', ACTIVE_REQUEST_STATES),
            ], limit=1)
            if same_date_duplicate:
                date_display = str(rec.start_date)
                if rec.end_date and rec.end_date != rec.start_date:
                    date_display += f" to {rec.end_date}"
                raise UserError(
                    "A leave request has already been submitted for that date.\n\n"
                    f"Leave Date: {date_display}\n"
                    f"Existing Leave Type: {same_date_duplicate.leave_type_id.name}"
                )

            # Block any date range that overlaps leave already approved for
            # this employee (permission requests are hour-based, so skipped).
            if not rec.leave_type_id.is_permission and rec.start_date:
                new_end = rec.end_date or rec.start_date
                approved = self.search([
                    ('id', '!=', rec.id),
                    ('user_id', '=', rec.user_id.id),
                    ('state', '=', 'approved'),
                    ('leave_type_id.is_permission', '=', False),
                    ('start_date', '<=', new_end),
                    '|',
                    ('end_date', '>=', rec.start_date),
                    '&', ('end_date', '=', False), ('start_date', '>=', rec.start_date),
                ], limit=1)
                if approved:
                    old_end = approved.end_date or approved.start_date
                    raise UserError(
                        "You already have approved leave covering some of these dates.\n\n"
                        f"Approved Leave: {approved.start_date} to {old_end} "
                        f"({approved.leave_type_id.name})"
                    )

            LeaveBalance = self.env['leave.balance']

            # See _balance_anchor: Dubai checks the leave month currently in
            # progress (one running balance all year); India checks the
            # request's own leave month.
            balance_anchor = rec._balance_anchor()
            balance_record = LeaveBalance.search([
                ('user_id', '=', rec.user_id.id),
                ('leave_type_id', '=', rec.leave_type_id.id),
                ('date', '=', balance_anchor)
            ], limit=1)
            current_balance = balance_record.balance if balance_record else 0
            if not balance_record and rec.leave_type_id.is_permission:
                current_balance = LeaveBalance._get_permission_balance(
                    rec.user_id, rec.leave_type_id, balance_anchor)

            # Multiple requests of the same leave type can share a leave
            # month now, but they all draw on the same leave.balance row.
            # Other requests still pending (not yet deducted - that only
            # happens at HR approval) have already claimed part of it, so
            # subtract their share before checking this one against what's
            # actually left, otherwise two pending requests could each pass
            # the check against the same undiminished balance.
            other_pending = rec.search([
                ('id', '!=', rec.id),
                ('user_id', '=', rec.user_id.id),
                ('leave_type_id', '=', rec.leave_type_id.id),
                ('state', 'in', ACTIVE_REQUEST_STATES),
                ('balance_deducted', '=', False),
            ])
            already_committed = sum(
                (r.hours_requested if r.leave_type_id.is_permission else r.days_requested)
                for r in other_pending
                if r._balance_anchor() == balance_anchor
            )
            available_balance = rec._projected_raw_balance(current_balance) - already_committed

            if rec.leave_type_id.is_permission:
                if not rec.hours_requested or rec.hours_requested <= 0:
                    raise UserError("Please specify hours requested for permission leave.")
                if rec.hours_requested > available_balance:
                    raise UserError(
                        f"Insufficient permission hours. Available: {available_balance} hrs, "
                        f"Requested: {rec.hours_requested} hrs"
                    )
            else:
                if not rec.end_date:
                    raise UserError("Please specify an end date.")
                if rec.is_half_day and not rec.leave_type_id.allows_half_day:
                    raise UserError(f"Half day is not applicable for {rec.leave_type_id.name}.")
                if rec.days_requested > available_balance:
                    if not rec._excess_to_lop_allowed():
                        raise UserError(
                            f"Insufficient leave balance for {rec.leave_type_id.name}. "
                            f"Available: {available_balance}, Requested: {rec.days_requested}"
                        )
                    excess = rec.days_requested - max(available_balance, 0.0)
                    rec._message_log(body=(
                        f"Leave balance for {rec.leave_type_id.name} covers "
                        f"{max(available_balance, 0.0):g} of {rec.days_requested:g} days: "
                        f"if approved, the last {excess:g} day(s) will be Loss of Pay."))

            if rec.is_dubai_sick_leave and not rec.dha_certificate:
                raise UserError(
                    "A DHA Sick Leave Certificate is mandatory for Dubai employees "
                    "requesting Sick Leave of 2 or more days."
                )

            manager_user = rec._get_employee_manager_user()
            if manager_user:
                rec.write({'state': 'waiting_manager', 'applied_date': fields.Datetime.now()})
                rec._send_mail_to_manager(manager_user)
            else:
                # No manager configured — skip to manager_approved, notify HR
                rec.write({'state': 'manager_approved', 'applied_date': fields.Datetime.now()})
                rec._send_mail_to_hr()

    def action_manager_approve(self):
        for rec in self:
            if rec.state != 'waiting_manager':
                raise UserError("Only leaves waiting for manager approval can be approved here.")
            manager_user = rec._get_employee_manager_user()
            if manager_user and self.env.user != manager_user:
                raise UserError("Only the direct manager of this employee can approve this request.")
            rec.write({'state': 'manager_approved'})
            rec._send_mail_to_hr()

    def action_manager_reject_wizard(self):
        self.ensure_one()
        manager_user = self._get_employee_manager_user()
        if manager_user and self.env.user != manager_user:
            raise UserError("Only the direct manager of this employee can reject this request.")
        return {
            'type': 'ir.actions.act_window',
            'name': 'Reject with Remarks',
            'res_model': 'leave.manager.reject.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_leave_id': self.id},
        }

    def action_hr_reject_wizard(self):
        self.ensure_one()
        if self.state != 'manager_approved':
            raise UserError("Only manager-approved leave requests can be rejected here.")
        return {
            'type': 'ir.actions.act_window',
            'name': 'Reject with Remarks',
            'res_model': 'leave.manager.reject.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_leave_id': self.id},
        }

    def action_open_approve_wizard(self):
        return {
            'type': 'ir.actions.act_window',
            'name': 'Approve Leave',
            'res_model': 'leave.approval.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_leave_id': self.id}
        }

    def action_reject(self):
        for rec in self:
            if rec.state not in ('waiting_manager', 'manager_approved'):
                raise UserError(
                    "Only requests waiting for approval can be rejected. "
                    "Use Cancel Leave to reverse a leave that is already approved."
                )
            rec.write({'balance_deducted': False, 'state': 'rejected'})

    def _restore_balance(self, rec):
        LeaveBalance = self.env['leave.balance']
        first_of_month = rec._balance_anchor()
        balance_record = LeaveBalance.search([
            ('user_id', '=', rec.user_id.id),
            ('leave_type_id', '=', rec.leave_type_id.id),
            ('date', '=', first_of_month)
        ], limit=1)
        if balance_record:
            if rec.leave_type_id.is_permission:
                balance_record.balance += rec.hours_requested
            else:
                # only what was actually taken from the balance: the days beyond it were LOP
                balance_record.balance += rec.days_requested - (rec.lop_excess_days or 0.0)

    def action_open_cancel_wizard(self):
        self.ensure_one()
        if self.state != 'approved':
            raise UserError("Only approved leave requests can be cancelled.")
        if not self.env.user.has_group('leave_management_rk.group_hr_manager'):
            raise UserError("Only HR can cancel an already-approved leave.")
        return {
            'type': 'ir.actions.act_window',
            'name': 'Cancel Leave',
            'res_model': 'leave.cancel.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_leave_id': self.id},
        }

    def action_cancel_approved(self):
        """Reverse an already-approved leave and restore its deducted balance.

        Distinct from Reject: Reject only applies before HR approval and never
        touches the balance (nothing was deducted yet); Cancel is the only path
        that can move a leave out of 'approved', and it always refunds whatever
        was deducted, keeping "rejected" (never granted) and "cancelled"
        (granted, then reversed) unambiguous in reporting.
        """
        if not self.env.user.has_group('leave_management_rk.group_hr_manager'):
            raise UserError("Only HR can cancel an already-approved leave.")
        for rec in self:
            if rec.state != 'approved':
                raise UserError("Only approved leave requests can be cancelled.")
            if rec.balance_deducted:
                self._restore_balance(rec)
            rec.write({'balance_deducted': False, 'state': 'cancelled', 'lop_excess_days': 0.0})

    def _send_mail_to_manager(self, manager_user):
        if not manager_user.email:
            return
        leave_type = self.leave_type_id.name
        duration = (f"{self.hours_requested} hrs" if self.leave_type_id.is_permission
                    else ("Half Day (0.5)" if self.is_half_day else f"{self.days_requested} day(s)"))
        date_info = str(self.start_date)
        if self.end_date and self.end_date != self.start_date:
            date_info += f" to {self.end_date}"
        body_html = f"""
            <p>Dear {manager_user.name},</p>
            <p><strong>{self.user_id.name}</strong> has submitted a leave request requiring your approval:</p>
            <table style="border-collapse:collapse;">
                <tr><td style="padding:4px 10px;"><b>Leave Type</b></td><td style="padding:4px 10px;">{leave_type}</td></tr>
                <tr><td style="padding:4px 10px;"><b>Date</b></td><td style="padding:4px 10px;">{date_info}</td></tr>
                <tr><td style="padding:4px 10px;"><b>Duration</b></td><td style="padding:4px 10px;">{duration}</td></tr>
                <tr><td style="padding:4px 10px;"><b>Reason</b></td><td style="padding:4px 10px;">{self.reason or '-'}</td></tr>
            </table>
            <p>Please log in and go to <b>Leave → Team Approval</b> to approve or reject.</p>
        """
        self.env['mail.mail'].sudo().create({
            'subject': f"Leave Approval Needed — {self.user_id.name} ({leave_type})",
            'body_html': body_html,
            'email_to': manager_user.email,
            'auto_delete': True,
        }).send()

    def _send_mail_to_hr(self):
        hr_group = self.env.ref('leave_management_rk.group_hr_manager', raise_if_not_found=False)
        if not hr_group:
            return
        hr_emails = [u.email for u in hr_group.users if u.email]
        if not hr_emails:
            return
        leave_type = self.leave_type_id.name
        duration = (f"{self.hours_requested} hrs" if self.leave_type_id.is_permission
                    else ("Half Day (0.5)" if self.is_half_day else f"{self.days_requested} day(s)"))
        date_info = str(self.start_date)
        if self.end_date and self.end_date != self.start_date:
            date_info += f" to {self.end_date}"
        body_html = f"""
            <p>Dear HR,</p>
            <p>The leave request from <strong>{self.user_id.name}</strong> has been approved by the department manager and requires your final approval:</p>
            <table style="border-collapse:collapse;">
                <tr><td style="padding:4px 10px;"><b>Leave Type</b></td><td style="padding:4px 10px;">{leave_type}</td></tr>
                <tr><td style="padding:4px 10px;"><b>Date</b></td><td style="padding:4px 10px;">{date_info}</td></tr>
                <tr><td style="padding:4px 10px;"><b>Duration</b></td><td style="padding:4px 10px;">{duration}</td></tr>
            </table>
            <p>Please go to <b>Leave → Team Approval</b> to proceed.</p>
        """
        self.env['mail.mail'].sudo().create({
            'subject': f"Leave Ready for HR Approval — {self.user_id.name}",
            'body_html': body_html,
            'email_to': ','.join(hr_emails),
            'auto_delete': True,
        }).send()

    def _sick_leave_units(self):
        """[(date, weight)] this request contributes, oldest first.

        A half-day request is a single 0.5-weighted unit; anything else is
        one 1.0-weighted unit per calendar day from start_date to end_date —
        the same granularity days_requested already uses, just exploded to
        one entry per day so a multi-day request can straddle a pay-tier
        boundary partway through (see get_dubai_sick_pay_split).
        """
        self.ensure_one()
        if self.is_half_day:
            return [(self.start_date, 0.5)]
        if not self.start_date or not self.end_date:
            return []
        units = []
        day = self.start_date
        while day <= self.end_date:
            units.append((day, 1.0))
            day += timedelta(days=1)
        return units

    @api.model
    def _dubai_sick_leave_types(self):
        """Leave types whose approved days count as Dubai Sick Leave: the Full Pay /
        Half Pay types, plus the plain Sick Leave type Dubai staff used before them."""
        types = self.env['leave.type'].sudo().with_context(active_test=False).search(
            [('sick_pay_tier', '!=', False)])
        legacy = self.env.ref('leave_management_rk.leave_type_sick', raise_if_not_found=False)
        return (types | legacy.sudo()) if legacy else types

    @api.model
    def _dubai_sick_limits(self):
        """(last full-pay day, last half-pay day) of a leave year: the Annual Entitlement
        of the Full Pay type (15) and that plus the Half Pay type's (15 + 30 = 45)."""
        types = self.env['leave.type'].sudo().search([('sick_pay_tier', '!=', False)])
        full = sum(types.filtered(lambda t: t.sick_pay_tier == 'full').mapped('annual_entitlement')) or 15.0
        half = sum(types.filtered(lambda t: t.sick_pay_tier == 'half').mapped('annual_entitlement')) or 30.0
        return full, full + half

    @api.model
    def _sick_leave_year(self, day):
        """Leave year a date belongs to: the year of its leave month (26 Dec 2026
        opens the January 2027 leave month, so it is in leave year 2027)."""
        return leave_month_anchor(day).year

    @api.model
    def _sick_leave_year_start(self, day):
        """First day of the leave year ``day`` is in (26 Dec of the year before)."""
        return leave_month_bounds(leave_month_anchor(day).replace(month=1))[0]

    @api.model
    def _dubai_sick_day_tiers(self, user, date_from, date_to, extra=None):
        """Every Dubai Sick Leave day of ``user`` between date_from and date_to, as
        [(request, date, tier, days)], tier in SICK_TIERS.

        All of the user's approved sick requests from the start of the leave year are
        laid out in date order and counted cumulatively (a half day counts 0.5, a day
        that crosses day 15 or 45 is split between the two tiers); the count restarts
        at each leave year. ``extra`` (a request not yet approved) is counted as if it
        were, so its form shows the split it will be paid at. Pending, rejected and
        cancelled requests never count."""
        if not user or not date_from or not date_to:
            return []
        date_from, date_to = fields.Date.to_date(date_from), fields.Date.to_date(date_to)
        year_start = self._sick_leave_year_start(date_from)
        requests = self.sudo().search([
            ('user_id', '=', user.id),
            ('leave_type_id', 'in', self._dubai_sick_leave_types().ids),
            ('state', '=', 'approved'),
            ('start_date', '<=', date_to),
            '|', ('end_date', '>=', year_start),
            '&', ('end_date', '=', False), ('start_date', '>=', year_start),
        ])
        units = [(day, req.id, req, weight)
                 for req in requests for day, weight in req._sick_leave_units()
                 if year_start <= day <= date_to]
        for req in (extra or self.browse()):
            if req.state == 'approved' and req in requests:
                continue
            units += [(day, 10 ** 12, req, weight) for day, weight in req._sick_leave_units()
                      if year_start <= day <= date_to]
        units.sort(key=lambda u: (u[0], u[1]))
        full_limit, half_limit = self._dubai_sick_limits()
        bounds = (('full', full_limit), ('half', half_limit), ('beyond', float('inf')))
        result, year, counted = [], None, 0.0
        for day, _key, req, weight in units:
            if self._sick_leave_year(day) != year:
                year, counted = self._sick_leave_year(day), 0.0
            low, first, last = 0.0, counted, counted + weight
            for tier, high in bounds:
                part = max(0.0, min(last, high) - max(first, low))
                if part and date_from <= day <= date_to:
                    result.append((req, day, tier, part))
                low = high
            counted = last
        return result

    @api.depends('user_id', 'employee_country', 'leave_type_id', 'start_date', 'end_date',
                 'is_half_day', 'state')
    def _compute_sick_pay_split(self):
        """This request's Full Pay / Half Pay / beyond-45 days, from its place in the
        employee's cumulative Sick Leave for the leave year."""
        sick_types = self._dubai_sick_leave_types()
        for rec in self:
            rec.is_dubai_sick_pool = bool(rec.employee_country == 'dubai'
                                          and rec.leave_type_id in sick_types)
            split = dict.fromkeys(SICK_TIERS, 0.0)
            if rec.is_dubai_sick_pool and rec.start_date and rec.state not in ('rejected', 'cancelled'):
                end = rec.end_date or rec.start_date
                for req, _day, tier, days in self._dubai_sick_day_tiers(
                        rec.user_id, rec.start_date, end, extra=rec):
                    if req == rec:
                        split[tier] += days
            rec.sick_full_pay_days = split['full']
            rec.sick_half_pay_days = split['half']
            rec.sick_beyond_days = split['beyond']

    @api.model
    def get_dubai_sick_pay_split(self, user, period_start, period_end):
        """Full Pay / Half Pay / beyond-45 day counts within [period_start, period_end]
        for ``user``'s approved Sick Leave, counted cumulatively over the leave year
        (see _dubai_sick_day_tiers) - read by Payroll for the Dubai payslip's Sick Leave
        lines. Only meaningful for Dubai employees - callers confirm the country."""
        result = {'full_pay_days': 0.0, 'half_pay_days': 0.0, 'beyond_days': 0.0}
        keys = {'full': 'full_pay_days', 'half': 'half_pay_days', 'beyond': 'beyond_days'}
        for _req, _day, tier, days in self._dubai_sick_day_tiers(user, period_start, period_end):
            result[keys[tier]] += days
        return result

    def write(self, vals):
        protected = {k for k in vals if k not in ('state', 'balance_deducted', 'paid', 'manager_remarks', 'applied_date',
                                                  'lop_excess_days')}
        if protected:
            for rec in self:
                if rec.state in ('approved', 'rejected', 'cancelled'):
                    raise UserError("You cannot modify a leave request that is already approved, rejected, or cancelled.")
        return super(LeaveRequest, self).write(vals)

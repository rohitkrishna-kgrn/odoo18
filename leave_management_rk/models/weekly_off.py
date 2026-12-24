"""Weekly-off and sandwich-leave engine (KGRN Leave and Weekly Off Payroll Calculation
Policy, 2026-12).

Every day of a pay period is classified once, so a day can never be deducted twice:

    outside      before joining / after leaving (contract window)
    weekly_off   the country's weekly off (Sunday by default)
    holiday      a public holiday of the employee's country
    working      any other day: approved leave first (paid, or unpaid = Loss of Pay type
                 or the part of a request beyond the balance), then worked / absent

Each weekly off is then judged on its own calendar week (Monday to Sunday), so weeks
that cross the 26th or the month end are always judged whole:

    1. the weekly off falls inside an approved leave request: that request already
       charged it to the leave balance (requests count calendar days), so it is paid
       when that day of the request is paid and unpaid when it is Loss of Pay;
    2. sandwich: full-day leave of any type on the last working day before AND the
       first working day after the weekly off: unpaid;
    3. otherwise paid. (There is no minimum of days worked in the week: the old
       "3 working days a week" rule was removed on request, 2026-12-22.)

An unpaid weekly off is Loss of Pay in payroll. Public holidays are never turned into
Loss of Pay. The rules apply in payroll only when the country's policy has
"Apply in Payroll" ticked (Leave > Configuration > Weekly Off Policy); the monthly
report can be generated either way.
"""
from collections import defaultdict
from datetime import datetime, time, timedelta

from pytz import UTC, timezone

from odoo import _, api, fields, models

DUBAI_TZ = timezone('Asia/Dubai')

WEEKLY_OFF_DAYS = {
    'sun': (6,),
    'sat_sun': (5, 6),
    'fri_sat': (4, 5),
}

REASON_LABELS = {
    'worked': 'Paid weekly off',
    'leave_paid': 'Paid: inside approved leave (charged to the leave balance)',
    'leave_unpaid': 'Unpaid: inside Loss of Pay leave',
    'sandwich': 'Unpaid: sandwich leave (%(before)s and %(after)s)',
}


class LeaveWeekoffPolicy(models.Model):
    _name = 'leave.weekoff.policy'
    _description = 'Weekly Off & Sandwich Leave Policy'
    _order = 'country'
    _rec_name = 'country'

    country = fields.Selection([('india', 'India'), ('dubai', 'Dubai')], required=True, string='Country')
    apply_in_payroll = fields.Boolean(
        string='Apply in Payroll', default=False,
        help="Ticked: payroll pays only eligible weekly offs and adds unpaid weekly offs to Loss of "
             "Pay. Unticked: every weekly off is paid, as before. The monthly report works either way.")
    weekly_off = fields.Selection([
        ('sun', 'Sunday'),
        ('sat_sun', 'Saturday and Sunday'),
        ('fri_sat', 'Friday and Saturday'),
    ], string='Weekly Off', required=True, default='sun')
    worked_day_source = fields.Selection([
        ('schedule', 'Every working day without leave'),
        ('attendance', 'Days with an attendance check-in'),
    ], string='Actual Working Days From', required=True, default='schedule',
        help="Every working day without leave: use while attendance is not being recorded. "
             "Days with an attendance check-in: strict, once everyone clocks in again.")
    sandwich_rule = fields.Boolean(
        string='Sandwich Leave', default=True,
        help="Full-day leave (any type) on the working day before and the working day after a "
             "weekly off makes that weekly off unpaid.")
    excess_leave_to_lop = fields.Boolean(
        string='Leave Beyond Balance Becomes LOP', default=False,
        help="Ticked: a request longer than the balance can be submitted and approved; the days "
             "beyond the balance are Loss of Pay. Unticked: the request is refused, as before.")

    refused_leave_lop = fields.Boolean(
        string='Refused Leave Not Attended Becomes LOP', default=True,
        help="Ticked: the working days of a REJECTED leave request on which the employee has no "
             "attendance check-in are Loss of Pay (a half-day request: half a day). Only counted in "
             "leave months in which the employee has check-ins at all - when nothing was recorded "
             "that month, payroll shows a warning instead, because attendance cannot tell whether "
             "they came in. Unticked: a rejected request changes nothing.")

    _sql_constraints = [('country_unique', 'unique(country)', 'One weekly-off policy per country.')]

    @api.depends('country')
    def _compute_display_name(self):
        labels = dict(self._fields['country']._description_selection(self.env))
        for policy in self:
            policy.display_name = _('%s weekly-off policy') % labels.get(policy.country, '')

    # ------------------------------------------------------------ lookup
    @api.model
    def _for_country(self, country):
        if not country:
            return self.browse()
        return self.sudo().search([('country', '=', country)], limit=1)

    @api.model
    def _payroll_policy(self, user):
        """The policy payroll must apply for this user, or an empty recordset."""
        policy = self._for_country(user.country if user else False)
        return policy if policy.apply_in_payroll else policy.browse()

    # ------------------------------------------------------------ engine
    def _holiday_dates(self, date_from, date_to):
        self.ensure_one()
        return self.env['public.holiday'].sudo()._dates_for(self.country, date_from, date_to)

    def _attended_dates(self, employee, date_from, date_to):
        if not employee:
            return set()
        atts = self.env['hr.attendance'].sudo().search([
            ('employee_id', '=', employee.id),
            ('check_in', '>=', datetime.combine(date_from - timedelta(days=1), time.min)),
            ('check_in', '<=', datetime.combine(date_to + timedelta(days=1), time.max)),
        ])
        return {a.check_in.replace(tzinfo=UTC).astimezone(DUBAI_TZ).date() for a in atts if a.check_in}

    def classify(self, user, employee=None, date_from=None, date_to=None, window=None):
        """Day-by-day classification of [date_from, date_to] for one employee.

        ``window`` = (first, last) payable day (contract / employment dates); days outside
        it are 'outside'. Returns {'days': {date: info}, 'summary': {...}} for the period
        only, although whole weeks around it are read."""
        self.ensure_one()
        date_from, date_to = fields.Date.to_date(date_from), fields.Date.to_date(date_to)
        off = set(WEEKLY_OFF_DAYS[self.weekly_off])
        # whole weeks, plus two weeks either side for the sandwich look-around
        start = date_from - timedelta(days=date_from.weekday() + 14)
        end = date_to + timedelta(days=6 - date_to.weekday() + 14)
        holidays = self._holiday_dates(start, end)
        leave_map = self.env['leave.request'].sudo()._day_map(user, start, end) if user else {}
        attended = self._attended_dates(employee, start, end)
        w_from, w_to = (window or (None, None))

        days = {}
        d = start
        while d <= end:
            info = {'date': d, 'kind': 'working', 'paid_leave': 0.0, 'unpaid_leave': 0.0,
                    'worked': 0.0, 'absent': 0.0, 'leave_name': False, 'attended': d in attended,
                    'weekoff_paid': False, 'reason': False, 'reason_code': False}
            leave = leave_map.get(d)
            if (w_from and d < w_from) or (w_to and d > w_to):
                info['kind'] = 'outside'
            elif d.weekday() in off:
                info['kind'] = 'weekly_off'
            elif d in holidays:
                info['kind'] = 'holiday'
                info['leave_name'] = holidays[d]
            else:
                if leave:
                    info['paid_leave'] = leave['paid']
                    info['unpaid_leave'] = leave['unpaid']
                    info['leave_name'] = leave['name']
                remaining = max(1.0 - info['paid_leave'] - info['unpaid_leave'], 0.0)
                if self.worked_day_source == 'schedule' or d in attended:
                    info['worked'] = remaining
                else:
                    info['absent'] = remaining
            if info['kind'] == 'weekly_off' and leave:
                info['leave_name'] = leave['name']
            days[d] = info
            d += timedelta(days=1)

        for d, info in days.items():
            if info['kind'] != 'weekly_off' or d < start + timedelta(days=7) or d > end - timedelta(days=7):
                continue
            self._judge_weekly_off(info, days, leave_map.get(d))

        period = {d: info for d, info in days.items() if date_from <= d <= date_to}
        return {'days': period, 'summary': self._summary(period)}

    def _judge_weekly_off(self, info, days, leave):
        d = info['date']
        fmt = {}
        if leave:
            code = 'leave_paid' if leave['paid'] >= leave['unpaid'] else 'leave_unpaid'
        else:
            code = 'worked'
            if self.sandwich_rule:
                before = self._neighbour_working_day(days, d, -1)
                after = self._neighbour_working_day(days, d, 1)
                if before and after and self._full_day_leave(before) and self._full_day_leave(after):
                    code = 'sandwich'
                    fmt.update(before=before['date'].strftime('%a %d %b'), after=after['date'].strftime('%a %d %b'))
        info['reason_code'] = code
        info['weekoff_paid'] = code in ('worked', 'leave_paid')
        info['reason'] = REASON_LABELS[code] % fmt

    @staticmethod
    def _neighbour_working_day(days, d, step):
        """Nearest working day before (step -1) / after (step 1) a weekly off, stepping
        over other weekly offs and public holidays."""
        cur = d + timedelta(days=step)
        while cur in days:
            kind = days[cur]['kind']
            if kind == 'working':
                return days[cur]
            if kind == 'outside':
                return None
            cur += timedelta(days=step)
        return None

    @staticmethod
    def _full_day_leave(info):
        return info['paid_leave'] + info['unpaid_leave'] >= 1.0

    @staticmethod
    def _summary(period):
        s = defaultdict(float)
        for info in period.values():
            kind = info['kind']
            s['days'] += 1
            if kind == 'outside':
                s['outside_days'] += 1
            elif kind == 'holiday':
                s['holidays'] += 1
            elif kind == 'weekly_off':
                s['weekly_off_days'] += 1
                if info['weekoff_paid']:
                    s['weekly_off_paid'] += 1
                else:
                    s['weekly_off_unpaid'] += 1
                    if info['reason_code'] == 'sandwich':
                        s['weekly_off_sandwich'] += 1
                    else:
                        s['weekly_off_in_lop_leave'] += 1
            else:
                s['working_days'] += 1
                s['worked_days'] += info['worked']
                s['paid_leave'] += info['paid_leave']
                s['unpaid_leave'] += info['unpaid_leave']
                s['absent_days'] += info['absent']
        return dict(s)

    # ------------------------------------------------------------ payroll helper
    @api.model
    def payroll_weekly_off(self, user, employee, date_from, date_to, window=None):
        """For payroll: None when the rules are off for this user's country (every weekly
        off paid, as before), else {'weekly_off_dates', 'paid_dates', 'unpaid_dates',
        'sandwich_dates', 'holiday_dates', 'summary'} of the period."""
        policy = self._payroll_policy(user)
        if not policy:
            return None
        res = policy.classify(user, employee, date_from, date_to, window=window)
        days = res['days']
        return {
            'policy': policy,
            'weekly_off_dates': {d for d, i in days.items() if i['kind'] == 'weekly_off'},
            'paid_dates': {d for d, i in days.items() if i['kind'] == 'weekly_off' and i['weekoff_paid']},
            'unpaid_dates': {d for d, i in days.items() if i['kind'] == 'weekly_off' and not i['weekoff_paid']},
            'sandwich_dates': {d for d, i in days.items() if i['reason_code'] == 'sandwich'},
            'holiday_dates': {d for d, i in days.items() if i['kind'] == 'holiday'},
            'summary': res['summary'],
            'days': days,
        }

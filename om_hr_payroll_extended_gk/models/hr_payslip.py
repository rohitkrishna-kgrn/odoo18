from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from odoo.addons.leave_management_rk.models.leave_period import leave_month_anchor

from . import tools

BASIC_ABOVE_PARAM = 'om_hr_payroll.india_basic_percent_above'


class _NoIndiaPfYet:
    """`india_pf` while the India Basic / EPF figures are being worked out (the Loss of Pay rule is evaluated
    for them before they exist): nothing set, every attribute 0 like Payroll's BrowsableObject."""

    def __getattr__(self, attr):
        if attr.startswith('__'):
            raise AttributeError(attr)
        return 0.0
BASIC_ABOVE_DEFAULT = 60.0


class HrPayslip(models.Model):
    _inherit = 'hr.payslip'

    country_line_id = fields.Many2one('payroll.country.line', string='Country Payroll Line',
                                      copy=False, index=True, ondelete='set null', readonly=True)
    country_batch_id = fields.Many2one(related='country_line_id.batch_id', store=True, string='Country Payroll Batch',
                                       index=True)
    country_batch_state = fields.Selection(related='country_line_id.batch_id.state', store=True,
                                           string='Payroll Approval')
    payroll_month = fields.Selection(related='country_line_id.batch_id.month', store=True, string='Month')
    payroll_year = fields.Selection(related='country_line_id.batch_id.year', store=True, string='Year')
    payroll_currency_id = fields.Many2one(related='country_line_id.currency_id', string='Currency')
    payroll_net = fields.Monetary(related='country_line_id.net', string='Net Salary',
                                  currency_field='payroll_currency_id')
    payroll_gross = fields.Monetary(related='country_line_id.gross', string='Gross Salary',
                                    currency_field='payroll_currency_id')
    payroll_company_name = fields.Char(related='country_line_id.company_name', string='Company Name')
    monthly_ctc = fields.Float(
        string='Monthly CTC', compute='_compute_monthly_ctc', digits=(16, 2),
        help="The contract's Monthly CTC (Contract > Salary Information > Monthly CTC = Wage + Employer "
             "Contributions), printed on the payslip. Country Payroll payslips use the payroll's copy of it: "
             "it follows the contract while the payroll is open and stays as it was once approved.")

    # India, Loss of Pay reduces the Monthly CTC (Payroll Country): the month's salary is split from the balance
    pf_basic_source = fields.Selection(selection_add=[('ctc_after_lop', 'Revised Monthly CTC')],
                                       ondelete={'ctc_after_lop': 'set null'})
    lop_in_ctc = fields.Boolean(string='LOP Taken off the Monthly CTC', readonly=True, copy=False)
    lop_ctc_days = fields.Float(string='LOP Days (Monthly CTC)', digits=(16, 2), readonly=True, copy=False)
    lop_ctc_amount = fields.Float(
        string='LOP Deduction on Monthly CTC', digits=(16, 2), readonly=True, copy=False,
        help="Monthly CTC / days in the period x Loss of Pay Days, taken off the Monthly CTC for this month.")
    lop_adjusted_ctc = fields.Float(
        string='Revised Monthly CTC', digits=(16, 2), readonly=True, copy=False,
        help="Monthly CTC - LOP Deduction on Monthly CTC: this month's salary (Wage, Basic, allowances, PF, ESI, Employer "
             "Contributions) is split from it with the contract's calculation.")
    lop_adjusted_wage = fields.Float(string='Wage after LOP', digits=(16, 2), readonly=True, copy=False)

    @api.depends('contract_id.monthly_ctc', 'country_line_id.contract_ctc')
    def _compute_monthly_ctc(self):
        for slip in self:
            s = slip.sudo()             # employees print their own payslip without payroll rights
            slip.monthly_ctc = s.country_line_id.contract_ctc if s.country_line_id.contract_ctc \
                else s.contract_id.monthly_ctc

    # ------------------------------------------------------------ payslip PDF
    def _payslip_work_location(self):
        """Work Location on the payslip: the employee's Country For Leave (India / Dubai)."""
        self.ensure_one()
        employee = self.sudo().employee_id
        if not employee.country_for_leave:
            return ''
        labels = dict(employee._fields['country_for_leave']._description_selection(self.env))
        return labels.get(employee.country_for_leave, employee.country_for_leave)

    def _leave_closing_balance(self, user, leave_type, anchor, since=None, default=0.0):
        """Closing balance of a leave type for the leave month ``anchor`` (26th - 25th, dated the 1st of the
        month it ends in): the Leave module's balance row of that month (approved leave already taken off,
        the same figure a leave request shows as available), else the latest earlier row (from ``since`` on),
        else ``default``."""
        domain = [('user_id', '=', user.id), ('leave_type_id', '=', leave_type.id), ('date', '<=', anchor)]
        if since:
            domain.append(('date', '>=', since))
        row = self.env['leave.balance'].sudo().search(domain, order='date desc', limit=1)
        return row.balance if row else default

    def _dubai_sick_leave_rows(self, user, anchor):
        """Dubai: Availed + Closing rows for each Sick Leave type (Full Pay, then Half Pay). Availed = this
        period's sick days in that pay tier (days 1-15 of the leave year full pay, 16-45 half pay, counted the
        way Leave pays them, the old plain Sick Leave included). Closing = the type's balance row in Leave for
        this leave month (or the latest earlier one this leave year); a month before those rows existed:
        the tier's entitlement minus the tier days used so far this leave year."""
        slip = self.sudo()
        Request = self.env['leave.request'].sudo()
        types = self.env['leave.type'].sudo().search([('sick_pay_tier', 'in', ('full', 'half'))], order='id')
        if not types:
            return []
        year_start = Request._sick_leave_year_start(slip.date_to)
        in_period = Request._dubai_sick_day_tiers(user, slip.date_from, slip.date_to)
        to_date = Request._dubai_sick_day_tiers(user, year_start, slip.date_to)
        full_limit, half_end = Request._dubai_sick_limits()
        limits = {'full': full_limit, 'half': half_end - full_limit}
        rows = []
        for tier in ('full', 'half'):
            for lt in types.filtered(lambda t: t.sick_pay_tier == tier):
                availed = sum((days for _req, _day, t, days in in_period if t == tier), 0.0)
                used = sum(days for _req, _day, t, days in to_date if t == tier)
                closing = self._leave_closing_balance(user, lt, anchor, since=leave_month_anchor(year_start),
                                                      default=max(limits[tier] - used, 0.0))
                rows += [(_('Availed %s', lt.name), availed), (_('Closing %s', lt.name), closing)]
        return rows

    def _payslip_leave_balance(self):
        """[(label, days)] of the payslip's Leave Balance box, from Leave: the accruing leave of the
        employee's country (India: Casual Leave; Dubai: Annual Leave) - accrued (the leave month's
        balance before this period's leave), availed in the period and the Closing balance - and the Sick
        Leave availed (Dubai: Availed + Closing for each Sick Leave type, Full Pay and Half Pay). Availed = days of
        approved leave in the period paid from the balance (days beyond the balance are Loss of Pay).
        Probation Status In Probation: no leave balance at all."""
        self.ensure_one()
        slip = self.sudo()
        employee = slip.employee_id
        user, country = employee.user_id, employee.country_for_leave
        if not user or not country or not slip.date_from or not slip.date_to:
            return []
        if employee.probation_status == 'in_probation':
            return []
        LeaveType = self.env['leave.type'].sudo()
        main = LeaveType.search([('accrual_mode', '=', 'accrue'), ('country_scope', '=', country)], limit=1)
        sick = LeaveType.search([('country_scope', '=', country), ('name', 'ilike', 'sick')])
        if not main and not sick:
            return []
        lop_type = self.env.ref('leave_management_rk.leave_type_lop', raise_if_not_found=False)
        requests = self.env['leave.request'].sudo().search([
            ('user_id', '=', user.id), ('state', '=', 'approved'),
            ('leave_type_id', 'in', (main | sick).ids),
            ('start_date', '<=', slip.date_to),
        ])
        availed = {lt.id: 0.0 for lt in main | sick}
        for leave in requests:
            for day, paid, _unpaid in leave._paid_unpaid_units(lop_type):
                if slip.date_from <= day <= slip.date_to:
                    availed[leave.leave_type_id.id] += paid
        rows = []
        anchor = leave_month_anchor(slip.date_to)
        if main:
            closing = self._leave_closing_balance(user, main, anchor)
            rows += [(_('Accrued %s', main.name), closing + availed[main.id]),
                     (_('Availed %s', main.name), availed[main.id]),
                     (_('Closing %s', main.name), closing)]
        if country == 'dubai':
            rows += self._dubai_sick_leave_rows(user, anchor)
        elif sick:
            rows.append((_('Availed Sick Leave'), sum(availed[lt.id] for lt in sick)))
        return [(label, round(days, 2)) for label, days in rows]

    def _payslip_is_india(self):
        """Employer Contributions are India only: a Country Payroll payslip follows its payroll's country
        (Leave Location), any other payslip the employee's Country For Leave Model."""
        self.ensure_one()
        slip = self.sudo()
        if slip.country_line_id.payroll_country_id:
            return slip.country_line_id.payroll_country_id.leave_location == 'india'
        return slip.employee_id.country_for_leave == 'india'

    def _payslip_employer_contributions(self):
        """[(label, amount)] of the payslip's Employer Contributions box: the contract's Employer
        Contributions (Contract > Salary Information: Employer EPS / EPF / ESI; Country Payroll payslips use
        the payroll's copy, frozen once approved). A row only with an amount; Employer ESI only when the
        payslip deducts the Employee ESI (as the ESI row is shown)."""
        self.ensure_one()
        if not self._payslip_is_india():
            return []
        slip = self.sudo()
        line, contract = slip.country_line_id, slip.contract_id
        if line:
            eps, epf, esi = line.contract_er_eps, line.contract_er_epf, line.contract_er_esi
        else:
            eps, epf, esi = contract.employer_eps_amount, contract.employer_epf_amount, contract.employer_esi_amount
        employee_esi = any(l.code == 'ESI' and round(l.total, 2) for l in slip.line_ids)
        rows = [(_('Employer EPS'), eps), (_('Employer EPF'), epf), (_('Employer ESI'), esi if employee_esi else 0.0)]
        return [(label, amount or 0.0) for label, amount in rows if round(amount or 0.0, 2)]

    @api.depends('worked_days_line_ids.number_of_days', 'country_line_id.working_days', 'country_line_id.lop_days')
    def _compute_lop_paid_days(self):
        """Country Payroll payslips: Work Days = the payroll's Working Days (days in the period without
        weekly offs, public holidays and days outside the contract); Paid Days = Work Days - LOP."""
        super()._compute_lop_paid_days()
        for slip in self:
            line = slip.sudo().country_line_id
            if line:
                slip.work_days = line.working_days
                slip.paid_days = max(line.working_days - slip.lop_days, 0.0)

    def _is_my_approved_payslip(self):
        """Ownership + approval, checked on every self-service download."""
        self.ensure_one()
        slip = self.sudo()
        return (slip.employee_id.user_id == self.env.user
                and slip.country_batch_state == 'approved'
                and slip.state == 'done')

    def action_download_my_payslip(self):
        self.ensure_one()
        if not self._is_my_approved_payslip():
            raise AccessError(_("You can only download your own approved payslips."))
        return {
            'type': 'ir.actions.act_url',
            'url': '/payroll/my-payslip/%s/download' % self.id,
            'target': 'self',
        }

    # ------------------------------------------------------------ numbering
    @api.model
    def _india_pf_settings(self):
        """+ Basic Salary % of the Monthly CTC above the threshold (60%)."""
        res = super()._india_pf_settings()
        try:
            res['india_basic_percent_above'] = float(self.env['ir.config_parameter'].sudo().get_param(
                BASIC_ABOVE_PARAM, BASIC_ABOVE_DEFAULT))
        except (TypeError, ValueError):
            res['india_basic_percent_above'] = BASIC_ABOVE_DEFAULT
        return res

    @api.model
    def _lop_days_of(self, by_code):
        """Loss of Pay Days of a payslip's worked days: the Loss of Pay rule's arithmetic."""
        total = by_code.get('WORK100', 0.0)
        accounted = sum(by_code.get(code, 0.0) for code in (
            'PRESENT', 'LEAVE', 'SICK_FULL_PAY_DAYS', 'SICK_HALF_PAY_DAYS', 'SICK_BEYOND_DAYS', 'SUNDAY', 'PH'))
        return round(max(total - accounted, 0.0) + by_code.get('LATE_DEDUCT', 0.0), 2)

    def _india_lop_ctc(self, contract, by_code):
        """India, Loss of Pay Reduces the Monthly CTC (Payroll Country), a month with LOP days: the month's
        Monthly CTC = Monthly CTC - Monthly CTC / days in the period x LOP days, split with the contract's
        calculation (Wage = CTC - Employer Contributions; Basic 60% of it above 25,000, else 70% of the
        Wage; a Basic typed on the contract is scaled by the same share instead). {} when it does not apply.
        The contract is never changed."""
        cfg = self.env['payroll.country']._india_config()
        contract = contract.sudo()
        if not cfg or not cfg.lop_reduces_ctc or contract.country_for_leave != 'india':
            return {}
        total = by_code.get('WORK100', 0.0)
        days = self._lop_days_of(by_code)
        ctc = contract.monthly_ctc or 0.0
        if not total or days <= 0 or ctc <= 0:
            return {}
        lop = round(min(ctc / total * days, ctc), 2)
        adjusted = round(ctc - lop, 2)
        settings = self._india_pf_settings()
        line = self.country_line_id.sudo() if len(self) == 1 else self.env['payroll.country.line']
        if contract.is_stipend or not contract._esi_allowed():
            covered = False
        elif line:
            covered = bool(line._esi_period().applicable)
        else:
            covered = bool(contract.esi_enabled)
        if not adjusted:
            wage = 0.0
        elif contract.epf_amount or contract.is_stipend:
            wage = contract._wage_from_ctc(adjusted, esi_covered=covered)
        else:
            # no Employee PF on the contract: no Employer EPS / EPF in its Monthly CTC either
            wage = round(adjusted - (contract._esi_of_ctc(adjusted, cfg, any_ctc=True)[1] if covered else 0.0), 2)
        # the contract's own split (70% / 60% rule) of the full Monthly CTC, or a Basic typed by hand
        if contract._india_ctc_above_threshold(ctc, settings):
            automatic = contract._india_basic_of_ctc(ctc, settings)
        else:
            automatic = contract._india_basic_of_wage(contract.wage, settings)
        if not round((contract.basic_salary or 0.0) - automatic, 2):
            basic = contract._india_basic_of_ctc(adjusted, settings) \
                if contract._india_ctc_above_threshold(adjusted, settings) \
                else contract._india_basic_of_wage(wage, settings)
        else:
            basic = round((contract.basic_salary or 0.0) * adjusted / ctc, 2)
        return {'days': days, 'ctc': ctc, 'lop': lop, 'adjusted_ctc': adjusted, 'wage': max(wage, 0.0),
                'basic': max(min(basic, wage), 0.0), 'ratio': adjusted / ctc}

    def _india_pf_values(self, contract, employee, localdict, rules):
        # the Loss of Pay rule's condition reads india_pf (lop_in_ctc), not there yet at this point
        pf = super()._india_pf_values(contract, employee, dict(localdict, india_pf=_NoIndiaPfYet()), rules)
        if not pf.get('applies'):
            return pf
        settings = self._india_pf_settings()
        worked = localdict.get('worked_days')
        by_code = {code: wd.number_of_days for code, wd in (worked.dict.items() if worked else [])}
        adjusted = self._india_lop_ctc(contract, by_code)
        if adjusted:
            # LOP month: every figure from the Revised Monthly CTC; the Loss of Pay rule then charges 0
            basic, wage = adjusted['basic'], adjusted['wage']
            remaining = max(round(wage - basic, 2), 0.0)
            for key, field in (('hra', 'hra'), ('da', 'da'), ('travel', 'travel_allowance'),
                               ('medical', 'medical_allowance')):
                pf[key] = min(round((contract[field] or 0.0) * adjusted['ratio'], 2), remaining)
                remaining = round(remaining - pf[key], 2)
            pf.update(basic=basic, basic_source='ctc_after_lop', allowance=remaining,
                      lop_amount=round(max(pf['salary'] - wage, 0.0), 2), salary_after_lop=wage,
                      epf=round(basic * pf['epf_rate'] / 100.0, 2), lop_in_ctc=True,
                      lop_ctc=adjusted)
        elif contract._india_basic_60_applies(settings):
            # Monthly CTC above 25,000: Basic = the contract's Basic Salary (60% of the Monthly CTC). A month
            # whose Salary After LOP falls below the threshold keeps the LOP rule (70% of Salary After LOP)
            # when that is lower, so Loss of Pay still lowers the PF as before.
            basic, source = pf['contract_basic'], 'contract'
            if pf['salary_after_lop'] < settings['india_basic_cap']:
                lop_basic = round(pf['salary_after_lop'] * settings['india_basic_percent'] / 100.0, 2)
                if lop_basic < basic:
                    basic, source = lop_basic, 'percent'
            remaining = max(round(pf['salary'] - basic, 2), 0.0)
            for key, field in (('hra', 'hra'), ('da', 'da'), ('travel', 'travel_allowance'),
                               ('medical', 'medical_allowance')):
                pf[key] = min(contract[field] or 0.0, remaining)
                remaining = round(remaining - pf[key], 2)
            pf.update(basic=basic, basic_source=source, allowance=remaining,
                      epf=round(basic * pf['epf_rate'] / 100.0, 2))
        cfg = self.env['payroll.country']._india_config()
        if cfg and cfg.pf_wage_cap and pf['basic'] > cfg.pf_wage_cap:
            # a Basic above 25,000: the PF is still taken on the PF wage cap (25,000)
            pf['epf'] = round(cfg.pf_wage_cap * pf['epf_rate'] / 100.0, 2)
        # Stipend (Salary Structure Type with No Deductions): the Basic split stays, no Employee PF
        if contract.structure_type_id.no_deductions:
            pf['epf'] = 0.0
        return pf

    # Payslip numbers (Payroll sequence salary.slip, gap-free) are given only when a payslip
    # is confirmed: Payroll's compute_sheet used to take one for every draft calculation,
    # so recalculated / deleted drafts left holes in the numbering.
    DRAFT_NUMBER = '/'

    def compute_sheet(self):
        unnumbered = self.filtered(lambda s: s.state in ('draft', 'verify') and not s.number)
        if unnumbered:
            unnumbered.write({'number': self.DRAFT_NUMBER})      # compute_sheet keeps an existing number
        res = super().compute_sheet()
        for slip in self:
            by_code = defaultdict(float)
            for wd in slip.worked_days_line_ids:
                by_code[wd.code] += wd.number_of_days
            adjusted = slip.pf_india and slip.contract_id and slip._india_lop_ctc(slip.contract_id, by_code)
            slip.write({'lop_in_ctc': bool(adjusted), 'lop_ctc_days': adjusted.get('days', 0.0) if adjusted else 0.0,
                        'lop_ctc_amount': adjusted.get('lop', 0.0) if adjusted else 0.0,
                        'lop_adjusted_ctc': adjusted.get('adjusted_ctc', 0.0) if adjusted else 0.0,
                        'lop_adjusted_wage': adjusted.get('wage', 0.0) if adjusted else 0.0})
        (self.filtered(lambda s: s.number == self.DRAFT_NUMBER)).write({'number': False})
        return res

    def _assign_payslip_number(self):
        # One continuous series for every company: the Payroll sequence is used whatever the
        # active company is (next_by_code would find nothing outside the sequence's company)
        todo = self.filtered(lambda s: not s.number or s.number == self.DRAFT_NUMBER)
        if not todo:
            return True
        seq = self.env['ir.sequence'].sudo().search([('code', '=', 'salary.slip')], order='company_id', limit=1)
        if not seq:
            raise UserError(_("The Payroll payslip sequence (salary.slip) is missing."))
        for slip in todo:
            slip.write({'number': seq._next()})
        return True

    def action_payslip_done(self):
        self.filtered(lambda s: s.state != 'done')._assign_payslip_number()
        return super().action_payslip_done()

    def unlink(self):
        locked = self.filtered(lambda s: s.country_line_id and s.country_batch_state in ('submitted', 'approved'))
        if locked and not self.env.context.get('payroll_country_system_write'):
            raise UserError(_("Payslip %s belongs to a submitted / approved country payroll batch.")
                            % ', '.join(locked.mapped(lambda s: s.number or s.name)))
        return super().unlink()

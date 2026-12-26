from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from . import tools

from .payroll_line import CONTRACT_COMPONENTS, WFH_DAYS

# Every contract deduction (Monthly Deductions) plus the Employer Contributions that come with PF / ESI:
# all 0 on a contract whose Salary Structure Type has No Deductions (Stipend)
STIPEND_ZERO_FIELDS = (
    'epf_amount', 'esi_amount', 'pt_amount', 'tds_amount', 'other_deduction',
    'employer_eps_amount', 'employer_epf_amount', 'employer_esi_amount', 'work_from_home',
)

# contract fields a Country Payroll line shows; all but the reference change the pay
CONTRACT_WATCH = set(CONTRACT_COMPONENTS.values()) | {
    'name', 'date_start', 'date_end', 'state', 'esi_amount', 'epf_amount', 'struct_id', 'resource_calendar_id',
    'esi_applicable', 'employer_eps_amount', 'employer_epf_amount', 'epf_manual', 'employer_pf_manual', 'esi_manual',
    'monthly_ctc', 'employer_esi_amount', 'employer_esi_manual', 'structure_type_id', 'esi_enabled',
    'work_from_home', 'wfh_days',
}
ESI_NO_LOCK_CTX = 'esi_no_lock'     # contract write made by the ESI lock itself


class HrPayrollStructureType(models.Model):
    _inherit = 'hr.payroll.structure.type'

    no_deductions = fields.Boolean(
        string='No Deductions',
        help="Contracts of this Salary Structure Type (e.g. Stipend) carry no deductions at all: no Employee PF, "
             "ESI, PT, TDS or Other Deduction, and no Employer Contributions. Country Payroll deducts nothing "
             "but Loss of Pay for absence.")

    def write(self, vals):
        res = super().write(vals)
        if vals.get('no_deductions'):
            contracts = self.env['hr.contract'].sudo().with_context(active_test=False).search(
                [('structure_type_id', 'in', self.ids)])
            contracts._clear_stipend_deductions()
        return res


class HrContract(models.Model):
    _inherit = 'hr.contract'

    is_stipend = fields.Boolean(
        string='Stipend (No Deductions)', related='structure_type_id.no_deductions',
        help="The Salary Structure Type has No Deductions (Stipend): no deductions or Employer Contributions "
             "can be put on this contract.")

    # Work From Home (India): Country Payroll deducts Gross / 30 x 4% x No. of Work From Home Days every month
    # the toggle is ON (payroll.country.line follows both, unless typed on the payroll for that month)
    work_from_home = fields.Boolean(
        string='Work From Home', tracking=True,
        help="India: ON = the Work From Home Deduction is taken off the salary every month: Gross / 30 x 4% x "
             "No. of Work From Home Days (30 days = 4% of the Gross).")
    wfh_days = fields.Float(
        string='No. of Work From Home Days', digits=(16, 2), default=30.0, tracking=True,
        help="Work From Home days a month the deduction is made for, 0 to 30. 30 by default: the full 4% of the "
             "Gross; e.g. 10 days = Gross / 30 x 4% x 10. It stays as typed for the next months until it is "
             "changed again; every change is recorded in the chatter.")

    @api.constrains('wfh_days')
    def _check_wfh_days(self):
        for contract in self:
            if not 0.0 <= contract.wfh_days <= WFH_DAYS:
                raise ValidationError(_("%(contract)s: No. of Work From Home Days must be between 0 and %(max)s.",
                                        contract=contract.display_name, max=WFH_DAYS))

    # ESI toggle (India): on / off by the ESI eligibility, locked for the contribution period
    # (April - September, October - March); see hr.employee.esi.period
    esi_enabled = fields.Boolean(
        string='ESI', compute='_compute_esi_enabled', store=True, readonly=True, copy=False, tracking=True,
        help="Set by the system, it cannot be changed by hand. ON when the employee is ESI applicable for the "
             "current contribution period (April - September or October - March): the Monthly CTC is within the "
             "ESI limit (21,000) when the period is decided. Once ON it stays ON until the period ends (30 "
             "September / 31 March), even if the salary goes above the limit. Once decided OFF it stays OFF for "
             "the period unless the salary comes down within the limit. Decided again when the next period begins.")
    esi_period_note = fields.Char(string='ESI Period', compute='_compute_esi_period_note')

    esi_applicable = fields.Selection([
        ('auto', 'Yes, when salary after LOP is within the ESI limit'),
        ('no', 'Never'),
    ], string='ESI Applicable', default='auto', required=True,
        help="Country Payroll ESI formula (India). Yes: ESI when the month's salary after LOP (gross "
             "earnings after Loss of Pay) is within the country's ESI limit (21,000), continued to the end "
             "of the Apr-Sep / Oct-Mar term once covered; employee 0.75%, employer 3.25%. Never: no ESI.")

    # India ESI: filled in from the wage (0.75% when the wage is within the ESI limit) and editable at
    # any time; a typed amount is what India Payroll deducts every month (like the Employee PF)
    esi_amount = fields.Monetary(
        string='Employee ESI', compute='_compute_esi_amount', store=True, readonly=False,
        help="India: employee ESI = 0.75% of the Monthly CTC (rounded up) when the Monthly CTC is within the "
             "ESI limit (21,000) and ESI Applicable is Yes. Can be typed at any time: a typed amount is what India "
             "Payroll deducts every month (0 = no ESI); otherwise India Payroll works ESI out every month "
             "from the salary after Loss of Pay. Changing the Wage (Monthly CTC) or ESI Applicable recalculates it.")
    esi_manual = fields.Boolean(
        string='ESI Typed', compute='_compute_esi_manual', store=True, readonly=False,
        help="The ESI amount was typed (it differs from 0.75% of the Wage): India Payroll deducts it as it is.")

    # India PF: calculated from the Basic Salary field (12% / 8.33% / 3.67% of Basic, Basic counted up
    # to the PF wage cap 25,000), editable; typed amounts are what India Payroll uses every month
    epf_amount = fields.Monetary(
        compute='_compute_epf_amount', store=True, readonly=False,
        help="India: Employee Provident Fund = 12% of the Basic Salary (Basic counted up to 25,000). "
             "Filled in from the Basic Salary and can be typed: a typed amount is what India Payroll deducts "
             "every month (0 = no PF). Changing the Basic Salary recalculates it.")
    epf_manual = fields.Boolean(
        string='Employee PF Typed', compute='_compute_epf_manual', store=True, readonly=False,
        help="Employee Provident Fund was typed (it differs from 12% of Basic): India Payroll uses it as it is.")
    employer_eps_amount = fields.Monetary(
        string='Employer EPS', compute='_compute_employer_pf', store=True, readonly=False,
        help="India, when the contract has an Employee Provident Fund: employer pension share = 8.33% of the "
             "Basic Salary (Basic counted up to 25,000, rounded up). Can be typed: a typed amount is what India "
             "Payroll uses every month. Changing the Basic Salary or Employee Provident Fund recalculates it. "
             "Part of the Monthly CTC: paid by the company on top of the Wage, never deducted from the salary.")
    employer_epf_amount = fields.Monetary(
        string='Employer EPF', compute='_compute_employer_pf', store=True, readonly=False,
        help="India: employer PF = 12% of the Basic Salary (rounded up) minus Employer EPS = 3.67%. Can be "
             "typed: a typed amount is what India Payroll uses every month. Part of the Monthly CTC: paid by the "
             "company on top of the Wage, never deducted from the salary.")
    employer_esi_amount = fields.Monetary(
        string='Employer ESI', compute='_compute_employer_esi', store=True, readonly=False,
        help="India: employer ESI = 3.25% of the Monthly CTC (rounded up), only when the employee is eligible "
             "for ESI (there is an Employee ESI amount); 0 otherwise. Part of the Monthly CTC (Wage = Monthly CTC - "
             "Employer EPS - Employer EPF - Employer ESI), paid by the company on top of the Wage, never deducted "
             "from the salary. Can be typed: a typed amount is what India Payroll uses every month the employee "
             "ESI is deducted. Changing the Wage or the Employee ESI recalculates it.")
    employer_esi_manual = fields.Boolean(
        string='Employer ESI Typed', compute='_compute_employer_esi_manual', store=True, readonly=False,
        help="Employer ESI was typed (it differs from 3.25% of the Monthly CTC): India Payroll uses it as it is.")
    employer_pf_manual = fields.Boolean(
        string='Employer PF Typed', compute='_compute_employer_pf_manual', store=True, readonly=False,
        help="Employer EPS / EPF were typed (they differ from the calculation): India Payroll uses them as they are.")

    # Monthly CTC (cost to company) = Wage + the employer's PF (Employer EPS + Employer EPF). Typing a
    # Monthly CTC (India) fills in the Wage = CTC - employer PF, and the Wage then splits as before.
    monthly_ctc = fields.Monetary(
        string='Monthly CTC', compute='_compute_monthly_ctc', store=True, readonly=False, tracking=True,
        help="Cost to company a month = Wage + Employer Contributions (Employer EPS + Employer EPF + Employer "
             "ESI, India). Typing it fills in the Wage automatically: Wage = Monthly CTC - the employer's 12% PF - "
             "the employer's ESI (3.25% of the Monthly CTC, when it is within the ESI limit), and the Wage is split into Basic "
             "Salary and Other Allowance as usual. Printed on the payslip.")

    def _employer_contributions(self):
        self.ensure_one()
        if self.country_for_leave != 'india' or self.is_stipend:
            return 0.0
        return (self.employer_eps_amount or 0.0) + (self.employer_epf_amount or 0.0) \
            + (self.employer_esi_amount or 0.0)

    @api.depends('wage', 'employer_eps_amount', 'employer_epf_amount', 'employer_esi_amount',
                 'employee_id.country_for_leave', 'structure_type_id.no_deductions')
    def _compute_monthly_ctc(self):
        for contract in self:
            employer = contract._employer_contributions()
            contract.monthly_ctc = round((contract.wage or 0.0) + employer, 2)

    def _india_basic_of_wage(self, wage, settings=None):
        """Basic Salary of the 70% rule (Monthly CTC up to the threshold): Basic % of the wage (70%), at
        most the Basic threshold."""
        settings = settings or self.env['hr.payslip']._india_pf_settings()
        basic = round(wage * settings['india_basic_percent'] / 100.0, 2)
        if settings['india_basic_cap']:
            basic = min(basic, settings['india_basic_cap'])
        return basic

    @api.model
    def _india_ctc_above_threshold(self, ctc, settings=None):
        """Monthly CTC above the Basic threshold (25,000): Basic Salary = 60% of the Monthly CTC."""
        settings = settings or self.env['hr.payslip']._india_pf_settings()
        return bool(settings['india_basic_cap'] and settings.get('india_basic_percent_above')
                    and (ctc or 0.0) > settings['india_basic_cap'])

    @api.model
    def _india_basic_of_ctc(self, ctc, settings=None):
        """Basic Salary of a Monthly CTC above the threshold: 60% of it (not capped: the PF wage cap of
        25,000 still limits the PF)."""
        settings = settings or self.env['hr.payslip']._india_pf_settings()
        return round((ctc or 0.0) * settings['india_basic_percent_above'] / 100.0, 2)

    def _india_basic_60_applies(self, settings=None):
        """The contract's Basic Salary follows the 60% of Monthly CTC rule (India, Monthly CTC above the
        threshold)."""
        self.ensure_one()
        return self.country_for_leave == 'india' and self._india_ctc_above_threshold(self.monthly_ctc, settings)

    @api.model
    def _employer_pf_of_basic(self, basic, cfg):
        """Employer EPS + EPF of a Basic Salary (12% of the PF wage: the Basic up to the PF wage cap)."""
        if not basic or not cfg:
            return 0.0
        return sum(cfg._employer_pf_split(cfg._pf_wage_for(0.0, basic)))

    def _employer_pf_of_wage(self, wage, cfg, settings):
        """Employer EPS + EPF of a Wage once it is split by the 70% rule."""
        return self._employer_pf_of_basic(self._india_basic_of_wage(wage, settings), cfg)

    def _esi_locked_on(self):
        """ESI is locked ON for the current contribution period: the Employer ESI applies whatever the CTC."""
        self.ensure_one()
        return bool(self._esi_allowed() and self._esi_current_period().applicable)

    def _ctc_of_split(self, wage, basic, cfg, locked_on=False):
        """Monthly CTC a Wage + Basic Salary give: Wage + Employer EPS / EPF (of the Basic) + Employer ESI."""
        base = round((wage or 0.0) + self._employer_pf_of_basic(basic, cfg), 2)
        return self._ctc_with_esi(cfg, any_ctc=locked_on, base=base)[0]

    def _india_basic_for_wage(self, wage, settings=None, cfg=None):
        """Basic Salary of a typed Wage (India): 70% of the Wage while the Monthly CTC it gives is within
        the threshold (25,000); above it, 60% of that Monthly CTC (the Basic where
        Basic = 60% x (Wage + Employer Contributions of that Basic))."""
        self.ensure_one()
        settings = settings or self.env['hr.payslip']._india_pf_settings()
        basic = self._india_basic_of_wage(wage, settings)
        if self.country_for_leave != 'india' or not settings.get('india_basic_percent_above'):
            return basic
        if self.is_stipend:         # no Employer Contributions: Monthly CTC = Wage
            return self._india_basic_of_ctc(wage, settings) if self._india_ctc_above_threshold(wage, settings) \
                else basic
        cfg = cfg if cfg is not None else self.env['payroll.country']._india_config()
        if not cfg:
            return basic
        locked_on = self._esi_locked_on()
        ctc = self._ctc_of_split(wage, basic, cfg, locked_on)
        if not self._india_ctc_above_threshold(ctc, settings):
            return basic
        new, seen = self._india_basic_of_ctc(ctc, settings), set()
        for _i in range(20):
            nxt = self._india_basic_of_ctc(self._ctc_of_split(wage, new, cfg, locked_on), settings)
            if nxt == new or nxt in seen:
                break
            seen.add(new)
            new = nxt
        estimate = self._ctc_of_split(wage, new, cfg, locked_on)
        # the employer PF is in whole rupees, so more than one CTC can give this Wage: take the lowest one
        # whose own Wage (Monthly CTC typed) is exactly this Wage, so typing the Wage or the CTC agree
        for candidate in sorted({round(estimate + k, 2) for k in range(-3, 4)}
                                | {float(round(estimate) + k) for k in range(-3, 4)}):
            if self._india_ctc_above_threshold(candidate, settings) \
                    and not round(self._wage_from_ctc(candidate) - wage, 2):
                return self._india_basic_of_ctc(candidate, settings)
        if not self._india_ctc_above_threshold(estimate, settings):
            return basic        # a Wage just at the threshold: the 70% rule stays
        return new

    def _esi_of_ctc(self, ctc, cfg, any_ctc=False):
        """(Employee ESI, Employer ESI) of a Monthly CTC: 0.75% / 3.25% of it (rounded up) when the CTC is
        within the ESI limit (21,000) and ESI Applicable is Yes; any_ctc: whatever the CTC (ESI typed)."""
        if not cfg or self.esi_applicable != 'auto' or not ctc or ctc <= 0:
            return 0.0, 0.0
        if not any_ctc and ctc > (cfg.esi_wage_threshold or 0.0):
            return 0.0, 0.0
        up = lambda rate: self.env['payroll.country.line']._round_rupee(ctc * (rate or 0.0) / 100.0, 'up')
        return up(cfg.esi_employee_rate), up(cfg.esi_employer_rate)

    def _ctc_with_esi(self, cfg=None, any_ctc=False, base=None):
        """(Monthly CTC, Employee ESI, Employer ESI) from the Wage and the Employer EPS / EPF (India). The
        Employer ESI is 3.25% of the Monthly CTC, which counts the Employer ESI itself: the CTC is the one
        where Wage + EPS + EPF + 3.25% of the CTC (rounded up) = the CTC. Not eligible (that CTC above
        the ESI limit, or ESI Applicable = Never): no ESI, CTC = Wage + EPS + EPF."""
        self.ensure_one()
        cfg = cfg if cfg is not None else self.env['payroll.country']._india_config()
        if base is None:
            base = round((self.wage or 0.0) + (self.employer_eps_amount or 0.0)
                         + (self.employer_epf_amount or 0.0), 2)
        if not cfg or self.country_for_leave != 'india' or self.esi_applicable != 'auto' or base <= 0 \
                or self.is_stipend:
            return base, 0.0, 0.0
        rate = cfg.esi_employer_rate or 0.0
        guess = int(base * rate / max(100.0 - rate, 1.0)) + 1
        # rounding up can leave two CTCs that fit (e.g. 40,000 and 40,001 with an Employer ESI of 1,300 /
        # 1,301): take the lower one, the CTC the Wage is worked out from (_wage_from_ctc)
        for k in range(max(guess - 10, 0), guess + 11):
            employee, employer = self._esi_of_ctc(round(base + k, 2), cfg, any_ctc)
            if employer and round(employer - k, 2) == 0:
                return round(base + k, 2), employee, employer
        return base, 0.0, 0.0

    def _wage_from_ctc(self, ctc, esi_covered=None):
        """India: the Wage for a Monthly CTC: Wage + Employer EPS + EPF (of the Basic) + Employer ESI (3.25%
        of the CTC, when it is within the ESI limit) = CTC. Monthly CTC above the threshold (25,000):
        Basic = 60% of the CTC, so the Employer EPS + EPF is known from the CTC itself. esi_covered: the
        payroll month's ESI decision (True / False) instead of today's toggle and the CTC's ESI limit."""
        self.ensure_one()
        cfg = self.env['payroll.country']._india_config()
        if not ctc or ctc <= 0 or not cfg or self.country_for_leave != 'india' or self.is_stipend:
            return ctc          # Stipend: no Employer Contributions, Wage = Monthly CTC
        settings = self.env['hr.payslip']._india_pf_settings()
        # ESI locked ON for the contribution period: the Employer ESI applies whatever the CTC
        if esi_covered is None:
            locked_on = self._esi_locked_on()
            employer_esi = self._esi_of_ctc(ctc, cfg, any_ctc=locked_on)[1]
        else:
            employer_esi = self._esi_of_ctc(ctc, cfg, any_ctc=True)[1] if esi_covered else 0.0
        target = round(ctc - employer_esi, 2)      # Wage + Employer EPS + EPF
        if self._india_ctc_above_threshold(ctc, settings):
            return round(target - self._employer_pf_of_basic(self._india_basic_of_ctc(ctc, settings), cfg), 2)
        employer_of = lambda w: self._employer_pf_of_wage(w, cfg, settings)
        # employer PF is a whole number of rupees: look for the share k with employer_of(target - k) = k,
        # near the estimate first (Wage + 12% of 70% of it = target)
        guess = int(employer_of(round(target / (1 + 0.7 * (cfg.pf_employer_rate or 0.0) / 100.0), 2)))
        top = int(employer_of(target)) + 2
        for k in sorted(range(0, top + 1), key=lambda k: abs(k - guess)):
            if round(employer_of(round(target - k, 2)) - k, 2) == 0:
                return round(target - k, 2)
        # rounding leaves no exact Wage: the largest Wage within the CTC
        for k in range(0, top + 1):
            if employer_of(round(target - k, 2)) <= k:
                return round(target - k, 2)
        return target

    @api.onchange('monthly_ctc')
    def _onchange_monthly_ctc(self):
        """India: a typed Monthly CTC fills in the Wage (CTC - Employer Contributions); the Wage is then
        split into Basic Salary / Other Allowance and the PF amounts follow, as when the Wage is typed
        (Monthly CTC above 25,000: Basic = 60% of the typed CTC)."""
        settings = self.env['hr.payslip']._india_pf_settings()
        for contract in self:
            if contract.country_for_leave != 'india' or not contract.monthly_ctc or contract.monthly_ctc < 0:
                continue
            current = (contract.wage or 0.0) + contract._employer_contributions()
            if not round(contract.monthly_ctc - current, 2):
                continue        # already Wage + Employer Contributions (e.g. the Wage was typed)
            ctc = contract.monthly_ctc
            wage = contract._wage_from_ctc(ctc)
            above = contract._india_ctc_above_threshold(ctc, settings)
            if round(wage - (contract.wage or 0.0), 2) or (
                    above and round(contract._india_basic_of_ctc(ctc, settings) - (contract.basic_salary or 0.0), 2)):
                contract.wage = wage
                contract._india_apply_split(settings, ctc=ctc)

    def _pf_formula(self, epf_amount=None):
        """(Employee EPF, Employer EPS, Employer EPF) from the Basic Salary field, as India Payroll
        calculates them for a full month. Employer shares only when there is an Employee PF."""
        self.ensure_one()
        cfg = self.env['payroll.country']._india_config()
        if not (cfg and self.country_for_leave == 'india' and self.basic_salary) or self.is_stipend:
            return 0.0, 0.0, 0.0
        pf_wage = cfg._pf_wage_for(0.0, self.basic_salary)
        employee = self.env['payroll.country.line']._round_rupee(pf_wage * cfg.pf_employee_rate / 100.0)
        epf_amount = self.epf_amount if epf_amount is None else epf_amount
        if not epf_amount:
            return employee, 0.0, 0.0
        return (employee,) + cfg._employer_pf_split(pf_wage)

    def _employer_pf_formula(self):
        return self._pf_formula()[1:]

    @api.depends('wage', 'employer_eps_amount', 'employer_epf_amount', 'esi_applicable',
                 'employee_id.country_for_leave', 'structure_type_id.no_deductions', 'esi_enabled')
    def _compute_esi_amount(self):
        cfg = self.env['payroll.country']._india_config()
        line = self.env['payroll.country.line']
        for contract in self:
            if contract.is_stipend:
                contract.esi_amount = 0.0                           # Stipend: no deductions
            elif contract.country_for_leave != 'india':
                contract.esi_amount = contract.esi_amount           # not India: as typed
            else:
                contract.esi_amount = contract._esi_formula(cfg, line)

    def _esi_formula(self, cfg=None, line=None):
        """Employee ESI for a full month: 0.75% of the Monthly CTC (rounded up) while the ESI toggle is ON
        (India), whatever the CTC (an employee who became applicable keeps ESI to the end of the period);
        0 while it is OFF."""
        self.ensure_one()
        if not self.esi_enabled:
            return 0.0
        return self._ctc_with_esi(cfg, any_ctc=True)[1]

    # ------------------------------------------------------------ ESI applicability (contribution period lock)
    def _esi_allowed(self):
        """ESI can apply at all: India, not a Stipend, ESI Applicable not Never."""
        self.ensure_one()
        return self.country_for_leave == 'india' and not self.is_stipend and (self.esi_applicable or 'auto') == 'auto'

    def _esi_eligible(self, cfg=None):
        """Within the ESI limit now: the Monthly CTC (Wage + Employer EPS / EPF + the Employer ESI itself)
        is at most the ESI wage limit (21,000)."""
        self.ensure_one()
        return self._esi_allowed() and bool(self._ctc_with_esi(cfg)[1])

    @api.model
    def _esi_today(self):
        return fields.Date.context_today(self)

    def _esi_current_period(self):
        """The employee's ESI decision for today's contribution period, or an empty recordset."""
        self.ensure_one()
        period = self.env['hr.employee.esi.period']
        employee = self.employee_id
        if not employee or not employee._origin.id:
            return period
        today = self._esi_today()
        start = period._bounds(today.year, today.month)[0]
        return period._find(employee._origin, start)

    def _esi_desired(self, cfg=None):
        """ESI toggle for today: the period's locked decision (ON stays ON; OFF turns ON only when the salary
        comes within the limit); no decision yet: within the limit, or covered on an earlier payroll."""
        self.ensure_one()
        if not self._esi_allowed():
            return False
        eligible = self._esi_eligible(cfg)
        rec = self._esi_current_period()
        if rec:
            return rec.applicable or eligible
        if eligible:
            return True
        employee = self.employee_id._origin
        if not employee.id:
            return False
        today = self._esi_today()
        keys = self.env['hr.employee.esi.period']._bounds(today.year, today.month)[3]
        return bool(self.env['hr.employee.esi.period']._earlier_payroll_coverage(employee, keys))

    @api.depends('wage', 'employer_eps_amount', 'employer_epf_amount', 'esi_applicable', 'employee_id',
                 'employee_id.country_for_leave', 'structure_type_id.no_deductions')
    def _compute_esi_enabled(self):
        cfg = self.env['payroll.country']._india_config()
        for contract in self:
            contract.esi_enabled = contract._esi_desired(cfg)

    @api.depends('esi_enabled', 'employee_id')
    def _compute_esi_period_note(self):
        today = self._esi_today()
        start, end, label, _keys = self.env['hr.employee.esi.period']._bounds(today.year, today.month)
        for contract in self:
            if not contract._esi_allowed():
                contract.esi_period_note = False
                continue
            rec = contract._esi_current_period()
            state = _("ON") if contract.esi_enabled else _("OFF")
            if rec:
                contract.esi_period_note = _("%(state)s - locked for %(label)s (until %(end)s)",
                                             state=state, label=label, end=end.strftime('%d %b %Y'))
            else:
                contract.esi_period_note = _("%(state)s - will be locked for %(label)s once saved",
                                             state=state, label=label)

    def _esi_lock(self):
        """Record (and lock) today's ESI decision for running India contracts; a salary that came within the
        ESI limit turns an OFF period ON (statutory coverage from then on). Then the toggle follows it."""
        period = self.env['hr.employee.esi.period']
        today = self._esi_today()
        cfg = self.env['payroll.country']._india_config()
        for contract in self.sudo().filtered(lambda c: c.state == 'open' and c.employee_id):
            if not contract._esi_allowed():
                desired = False
            else:
                rec = period._decide(contract, today.year, today.month)
                if not rec.applicable and contract._esi_eligible(cfg):
                    rec.write({'applicable': True, 'contract_id': contract.id, 'basis_ctc': contract.monthly_ctc,
                               'decided_on': fields.Datetime.now(),
                               'reason': _("Monthly CTC came within the ESI limit on %s")
                               % today.strftime('%d %b %Y')})
                desired = rec.applicable
            if contract.esi_enabled != desired:
                contract.with_context(**{ESI_NO_LOCK_CTX: True}).write({'esi_enabled': desired})

    @api.model
    def _cron_esi_period(self):
        """Daily: decide every running India contract's ESI for the current contribution period (a new period
        on 1 April / 1 October is decided afresh from the Monthly CTC)."""
        contracts = self.sudo().search([('state', '=', 'open')])
        contracts.filtered(lambda c: c.country_for_leave == 'india' or c.esi_enabled)._esi_lock()

    def _check_esi_amount_vals(self, vals):
        """The Employee ESI follows the locked toggle: it cannot be removed (0) while ESI is ON for the period,
        nor typed while it is OFF."""
        if 'esi_amount' not in vals:
            return
        for contract in self.filtered(lambda c: c.country_for_leave == 'india' and not c.is_stipend):
            if contract.esi_enabled and not contract.esi_amount:
                raise ValidationError(_(
                    "%s: the employee is ESI applicable for this contribution period. The Employee ESI cannot be "
                    "removed until the period ends.") % contract.display_name)
            if not contract.esi_enabled and contract.esi_amount:
                raise ValidationError(_(
                    "%s: the employee is not ESI applicable for this contribution period, so no Employee ESI can "
                    "be deducted until the next period.") % contract.display_name)

    @api.depends('wage', 'esi_applicable', 'structure_type_id.no_deductions', 'esi_enabled')
    def _compute_esi_manual(self):
        # a new Wage / ESI Applicable brings the calculated ESI back
        self.esi_manual = False

    @api.depends('basic_salary', 'structure_type_id.no_deductions')
    def _compute_epf_amount(self):
        for contract in self:
            if contract.is_stipend:
                contract.epf_amount = 0.0                       # Stipend: no deductions
            elif contract.country_for_leave == 'india':
                contract.epf_amount = contract._pf_formula()[0]
            else:
                contract.epf_amount = contract.epf_amount       # Dubai: as typed

    @api.depends('basic_salary', 'structure_type_id.no_deductions')
    def _compute_epf_manual(self):
        # a new Basic Salary brings the calculated Employee PF back
        self.epf_manual = False

    @api.depends('basic_salary', 'epf_amount', 'employee_id.country_for_leave', 'structure_type_id.no_deductions')
    def _compute_employer_pf(self):
        # India only (Country For Leave Model): another country, or a change away from India, clears them
        for contract in self:
            contract.employer_eps_amount, contract.employer_epf_amount = contract._employer_pf_formula()

    @api.depends('wage', 'employer_eps_amount', 'employer_epf_amount', 'esi_amount', 'esi_applicable',
                 'employee_id.country_for_leave', 'structure_type_id.no_deductions')
    def _compute_employer_esi(self):
        cfg = self.env['payroll.country']._india_config()
        for contract in self:
            contract.employer_esi_amount = contract._employer_esi_formula(cfg)

    def _employer_esi_formula(self, cfg=None):
        """Employer ESI for a full month: 3.25% of the Monthly CTC (rounded up) when there is an Employee
        ESI (an Employee ESI typed above the ESI limit counts too)."""
        self.ensure_one()
        if self.country_for_leave != 'india' or not self.esi_amount or not self.wage or self.is_stipend:
            return 0.0
        return self._ctc_with_esi(cfg, any_ctc=True)[2]

    @api.depends('wage', 'esi_amount', 'esi_applicable', 'employee_id.country_for_leave',
                 'structure_type_id.no_deductions')
    def _compute_employer_esi_manual(self):
        # a new Wage / Employee ESI brings the calculated Employer ESI back
        self.employer_esi_manual = False

    @api.depends('basic_salary', 'epf_amount', 'employee_id.country_for_leave', 'structure_type_id.no_deductions')
    def _compute_employer_pf_manual(self):
        # a change of Basic / Employee PF / country brings the calculated amounts back
        self.employer_pf_manual = False

    # India: the contract components that come before Other Allowance (Other Allowance = the rest)
    INDIA_FIXED_PARTS = ('basic_salary', 'hra', 'da', 'travel_allowance', 'medical_allowance')

    @api.onchange('wage')
    def _onchange_wage_india_split(self):
        """India: a typed Wage is split the way India Payroll pays it: Basic Salary = 70% of the wage while
        the Monthly CTC is up to 25,000 (the Basic threshold), 60% of the Monthly CTC above it; Other
        Allowance = the rest. House Rent, Conveyance, Special and Medical are cleared (each stays editable
        after the split)."""
        self._india_apply_split(self.env['hr.payslip']._india_pf_settings())

    def _india_apply_split(self, settings, ctc=None):
        """Split the Wage into Basic Salary (70% / 60% of the Monthly CTC rule) and Other Allowance. ctc:
        the Monthly CTC the Wage was worked out from (its 60% is the Basic when above the threshold)."""
        cfg = self.env['payroll.country']._india_config()
        for contract in self:
            if contract.country_for_leave != 'india' or not contract.wage or contract.wage < 0:
                continue
            if not ctc and contract._india_ctc_above_threshold(contract.monthly_ctc, settings) \
                    and not round(contract._wage_from_ctc(contract.monthly_ctc) - contract.wage, 2):
                ctc = contract.monthly_ctc      # the Wage came from this (typed) Monthly CTC
            if ctc and contract._india_ctc_above_threshold(ctc, settings):
                basic = contract._india_basic_of_ctc(ctc, settings)
            else:
                basic = contract._india_basic_for_wage(contract.wage, settings, cfg)
            contract.basic_salary = basic
            contract.hra = contract.da = contract.travel_allowance = contract.medical_allowance = 0.0
            contract.other_allowance = round(contract.wage - basic, 2)

    @api.onchange(*INDIA_FIXED_PARTS)
    def _onchange_india_other_allowance(self):
        """India: Other Allowance balances the components to the Wage (Wage - Basic - House Rent -
        Special - Conveyance - Medical, never below 0); it stays editable afterwards."""
        for contract in self:
            if contract.country_for_leave != 'india' or not contract.wage or contract.wage < 0:
                continue
            fixed = sum(contract[f] or 0.0 for f in self.INDIA_FIXED_PARTS)
            contract.other_allowance = max(round(contract.wage - fixed, 2), 0.0)

    @api.onchange('structure_type_id')
    def _onchange_structure_type_stipend(self):
        """Stipend (No Deductions): the typed deductions are cleared on the form at once (Employee PF / ESI
        and the Employer Contributions are calculated to 0 by their computes)."""
        for contract in self:
            if contract.is_stipend:
                contract.pt_amount = contract.tds_amount = contract.other_deduction = 0.0
                contract.work_from_home = False

    def _check_stipend_vals(self, vals):
        """A deduction typed on a Stipend contract is refused (the form hides them; this catches the
        payroll popup / sheet, imports and the API)."""
        typed = [f for f in STIPEND_ZERO_FIELDS if vals.get(f)]
        if not typed:
            return
        for contract in self.filtered('is_stipend'):
            raise ValidationError(_(
                "%(contract)s is a %(type)s contract: it cannot have any deductions (%(fields)s).",
                contract=contract.display_name, type=contract.structure_type_id.name,
                fields=', '.join(contract._fields[f].string for f in typed)))

    def _clear_stipend_deductions(self):
        """Stipend contracts: every deduction and Employer Contribution back to 0 (typed flags off)."""
        for contract in self.filtered('is_stipend'):
            vals = {f: 0.0 for f in STIPEND_ZERO_FIELDS if contract[f]}
            vals.update({f: False for f in ('epf_manual', 'esi_manual', 'employer_pf_manual', 'employer_esi_manual')
                         if contract[f]})
            if vals:
                super(HrContract, contract).write(vals)

    @api.model_create_multi
    def create(self, vals_list):
        contracts = super().create(vals_list)
        for contract, vals in zip(contracts, vals_list):
            contract._check_stipend_vals(vals)
            contract._flag_typed_pf(vals)
        contracts._clear_stipend_deductions()
        contracts._esi_lock()
        for contract, vals in zip(contracts, vals_list):
            contract._check_esi_amount_vals(vals)
        return contracts

    def _flag_typed_pf(self, vals):
        """Typed Employee PF / Employer EPS / EPF: kept (and used by India Payroll) when they differ
        from the calculation."""
        for contract in self:
            if contract.country_for_leave != 'india':
                continue
            formula = contract._pf_formula()
            flags = {}
            if 'epf_amount' in vals and 'epf_manual' not in vals:
                flags['epf_manual'] = bool(round(contract.epf_amount - formula[0], 2))
            if 'esi_amount' in vals and 'esi_manual' not in vals:
                flags['esi_manual'] = bool(round(contract.esi_amount - contract._esi_formula(), 2))
            if 'employer_esi_amount' in vals and 'employer_esi_manual' not in vals:
                flags['employer_esi_manual'] = bool(round(contract.employer_esi_amount
                                                          - contract._employer_esi_formula(), 2))
            if {'employer_eps_amount', 'employer_epf_amount'} & set(vals) and 'employer_pf_manual' not in vals:
                flags['employer_pf_manual'] = any(round(t - f, 2) for t, f in zip(
                    (contract.employer_eps_amount, contract.employer_epf_amount), formula[1:]))
            flags = {k: v for k, v in flags.items() if contract[k] != v}
            if flags:
                super(HrContract, contract.with_context(payroll_no_line_sync=True)).write(flags)

    def write(self, vals):
        res = super().write(vals)
        self._check_stipend_vals(vals)
        self._flag_typed_pf(vals)
        if 'structure_type_id' in vals or set(vals) & set(STIPEND_ZERO_FIELDS):
            self.with_context(payroll_no_line_sync=True)._clear_stipend_deductions()
        if not self.env.context.get(ESI_NO_LOCK_CTX):
            self._esi_lock()
            self._check_esi_amount_vals(vals)
        keys = set(vals) & CONTRACT_WATCH
        if keys:
            # open payroll lines show (and pay) the same values as the contract
            self.env['payroll.country.line']._sync_from_source(
                [('contract_id', 'in', self.ids)], recalc=bool(keys - {'name'}))
        return res


class ResPartnerBank(models.Model):
    _inherit = 'res.partner.bank'

    def write(self, vals):
        res = super().write(vals)
        if set(vals) & {'acc_number', 'acc_holder_name', 'bank_id'}:
            # the employee's core Bank Account feeds the payroll bank details
            employees = self.env['hr.employee'].sudo().with_context(active_test=False).search(
                [('bank_account_id', 'in', self.ids)])
            if employees:
                self.env['payroll.country.line']._sync_from_source(
                    [('employee_id', 'in', employees.ids)], recalc=False)
        return res

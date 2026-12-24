from datetime import date

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models

from . import tools


class HrEmployeeEsiPeriod(models.Model):
    """ESI applicability of an India employee for one contribution period (April - September or
    October - March). Decided once per period and then locked: an employee who is ESI applicable stays
    so until the period ends whatever the salary does; one who is not stays out, unless the salary comes
    down within the ESI limit during the period (statutory coverage from then on, locked again).
    Reassessed for every new period. The contract's ESI toggle and Country Payroll follow it."""
    _name = 'hr.employee.esi.period'
    _description = 'ESI Contribution Period'
    _order = 'period_start desc, employee_id'
    _rec_name = 'period_label'

    employee_id = fields.Many2one('hr.employee', string='Employee', required=True, index=True, ondelete='cascade')
    contract_id = fields.Many2one('hr.contract', string='Decided on Contract', ondelete='set null')
    period_start = fields.Date(string='Period Start', required=True, index=True)
    period_end = fields.Date(string='Period End', required=True)
    period_label = fields.Char(string='Contribution Period', required=True)
    applicable = fields.Boolean(string='ESI Applicable', readonly=True)
    basis_ctc = fields.Float(string='Monthly CTC at Decision', digits=(16, 2), readonly=True)
    reason = fields.Char(string='Decided By', readonly=True)
    decided_on = fields.Datetime(string='Decided On', readonly=True, default=fields.Datetime.now)

    _sql_constraints = [
        ('employee_period_unique', 'unique(employee_id, period_start)',
         'An employee has one ESI decision per contribution period.'),
    ]

    @api.model
    def _bounds(self, year, month):
        """(start date, end date, label, period keys) of the contribution period of (year, month)."""
        sy, sm = tools.esi_term_start(year, month)
        start = date(sy, sm, 1)
        return start, start + relativedelta(months=6, days=-1), tools.esi_term_label(sy, sm), \
            tools.esi_term_keys(sy, sm)

    @api.model
    def _find(self, employee, start):
        return self.sudo().search([('employee_id', '=', employee.id), ('period_start', '=', start)], limit=1)

    @api.model
    def _earlier_payroll_coverage(self, employee, keys, exclude_line=None):
        """None when no Country Payroll line of this employee exists earlier in the period; else whether
        any of them was ESI covered (the period's status was decided by the first payroll)."""
        domain = [('employee_id', '=', employee.id), ('period_key', 'in', keys), ('is_live', '=', True)]
        if exclude_line:
            domain += [('id', '!=', exclude_line.id), ('period_key', '<', exclude_line.period_key)]
        lines = self.env['payroll.country.line'].sudo().search(domain)
        if not lines:
            return None
        return any(lines.mapped('esi_covered'))

    @api.model
    def _decide(self, contract, year, month, exclude_line=None, reason=None):
        """The period record of (year, month) for the contract's employee, created when missing: applicable
        when an earlier payroll of the period covered ESI, else when the contract is within the ESI limit."""
        start, end, label, keys = self._bounds(year, month)
        employee = contract.employee_id
        rec = self._find(employee, start)
        if rec:
            return rec
        earlier = self._earlier_payroll_coverage(employee, keys, exclude_line)
        eligible = contract._esi_eligible()
        if earlier:
            applicable, why = True, _("ESI deducted on an earlier payroll of the period")
        else:
            applicable = eligible
            why = reason or _("Monthly CTC at the start of the period")
        return self.sudo().create({
            'employee_id': employee.id,
            'contract_id': contract.id,
            'period_start': start,
            'period_end': end,
            'period_label': label,
            'applicable': applicable,
            'basis_ctc': contract.monthly_ctc,
            'reason': why,
        })

from odoo import fields, models

PROBATION_STATUSES = [
    ('in_probation', 'In Probation'),
    ('completed', 'Completed'),
]


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    probation_status = fields.Selection(
        PROBATION_STATUSES, string='Probation Status', default='in_probation', required=True, tracking=True,
        groups='hr.group_hr_user',
        help="In Probation: the employee cannot request the leave types marked Not During Probation (Casual Leave "
             "and Sick Leave), and the payslip shows no Closing Leave Balance. Completed: those leave types and "
             "the payslip's Closing Leave Balance (India: Casual Leave; Dubai: Annual and Sick Leave) apply.")


class ResUsers(models.Model):
    _inherit = 'res.users'

    def _leave_in_probation(self):
        """The user's employee is In Probation (an active employee first, else an archived one)."""
        self.ensure_one()
        Employee = self.env['hr.employee'].sudo().with_context(active_test=False)
        employee = Employee.search([('user_id', '=', self.id)], order='active desc, id', limit=1)
        return bool(employee) and employee.probation_status == 'in_probation'

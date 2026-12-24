"""Dubai Annual Leave: 30 days per DOJ cycle (client requirement 2026-11-30).

The type keeps its 2 days a month and its Annual Entitlement of 30; the 6 days
between them (30 - 12 x 2) are now credited as 1 extra day in every even leave
month of the employee's 12-month DOJ cycle (2, 3, 2, 3 ... = 30), see
leave.balance._doj_cycle_accrued. No configuration changes.

Balances are adjusted, not rebuilt: every Annual Leave row of the leave month in
progress and every row already projected for a later month gets the extra days
its cycle has earned so far (+1 per even month already reached). Approvals
already deducted and manual edits made in Employee Leave Balance are kept as
they are. Rows of earlier leave months are history and are left alone.
"""
import logging

from odoo import api, SUPERUSER_ID, fields
from odoo.addons.leave_management_rk.models.leave_period import leave_month_anchor

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    lt = env.ref('leave_management_rk.leave_type_annual_dubai', raise_if_not_found=False)
    if not lt:
        return
    old_monthly = lt.monthly_accrual_days
    old_cap = lt.annual_entitlement if lt.cap_at_entitlement else 0.0

    Balance = env['leave.balance'].with_context(no_balance_cascade=True)
    current = leave_month_anchor(fields.Date.today())
    adjusted = 0
    for user in Balance._leave_eligible_users().filtered(lambda u: u.country == 'dubai'):
        if not Balance._uses_doj_cycle(user, lt):
            continue
        rows = Balance.search([('user_id', '=', user.id), ('leave_type_id', '=', lt.id),
                               ('date', '>=', current)], order='date')
        for row in rows:
            months = Balance._doj_cycle_months_elapsed(user, row.date)
            if not months:
                continue
            old = old_monthly * months
            if old_cap:
                old = min(old, old_cap)
            delta = Balance._doj_cycle_accrued(lt, months) - old
            if delta:
                row.balance = (row.balance or 0.0) + delta
                adjusted += 1
    _logger.info("Dubai Annual Leave 30-day rule: %s balance rows adjusted", adjusted)

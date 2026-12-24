import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Probation Status: every employee that already exists is Completed (nothing changes for them; only
    employees created from now on start In Probation). Casual Leave and Sick Leave (India Sick, Dubai Full /
    Half Pay) are Not During Probation."""
    cr.execute("UPDATE hr_employee SET probation_status = 'completed'")
    _logger.info("Probation Status: %s existing employees set to Completed", cr.rowcount)
    cr.execute("""
        UPDATE leave_type SET probation_restricted = TRUE
         WHERE id IN (SELECT res_id FROM ir_model_data
                       WHERE module = 'leave_management_rk' AND model = 'leave.type'
                         AND name IN ('leave_type_casual', 'leave_type_sick',
                                      'leave_type_sick_full_pay_dubai', 'leave_type_sick_half_pay_dubai'))""")
    _logger.info("Leave types Not During Probation: %s", cr.rowcount)

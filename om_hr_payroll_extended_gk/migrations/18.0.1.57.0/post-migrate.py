import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

EDITABLE = ('draft', 'calculated', 'rejected', 'resubmit')
NOTE = "Employer Contribution: paid on top of the salary, not deducted from Net."


def migrate(cr, version):
    """Employer EPS / EPF / ESI are Employer Contributions (part of the Monthly CTC), no longer taken off
    Net: open payrolls are re-totalled. Contracts get a Monthly CTC (Wage + Employer EPS + EPF, computed on
    install); payroll lines get their copy of it. Approved payrolls keep their figures."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    Contract = env['hr.contract'].with_context(active_test=False, payroll_no_line_sync=True)
    contracts = Contract.search([])
    env.add_to_compute(Contract._fields['monthly_ctc'], contracts)
    contracts.flush_recordset(['monthly_ctc'])

    Line = env['payroll.country.line'].with_context(active_test=False)
    lines = Line.search([])
    open_lines = lines.filtered(lambda l: l.batch_id.state in EDITABLE)
    for line in lines:
        ctc = line.contract_id.monthly_ctc if line in open_lines else \
            (line.contract_wage or 0.0) + (line.pf_employer_eps or 0.0) + (line.pf_employer_epf or 0.0)
        cr.execute("UPDATE payroll_country_line SET contract_ctc = %s WHERE id = %s", (ctc, line.id))
    lines.invalidate_recordset(['contract_ctc'])

    # open payrolls: Total Deductions / Net without the employer shares, and the payslips' NET line too
    for line in open_lines:
        if line.payslip_id:
            line._readd_totals(line.payslip_id)
    for fname in ('gross', 'total_other_deductions', 'total_deductions', 'net'):
        env.add_to_compute(Line._fields[fname], open_lines)
    batches = open_lines.batch_id
    Batch = env['payroll.country.batch']
    for fname in ('total_gross', 'total_deductions', 'total_net'):
        if fname in Batch._fields and Batch._fields[fname].store:
            env.add_to_compute(Batch._fields[fname], batches)
    env.flush_all()

    for xmlid in ('rule_payroll_employer_eps', 'rule_payroll_employer_epf', 'rule_payroll_employer_esi'):
        rule = env.ref('om_hr_payroll_extended_gk.%s' % xmlid, raise_if_not_found=False)
        if rule and rule.note and "Deducted from the employee's Net." in rule.note:
            rule.note = rule.note.replace("Deducted from the employee's Net.", NOTE)
    _logger.info("Monthly CTC filled on %s contracts and %s payroll lines; %s open payroll lines re-totalled "
                 "(employer shares no longer taken off Net)", len(contracts), len(lines), len(open_lines))

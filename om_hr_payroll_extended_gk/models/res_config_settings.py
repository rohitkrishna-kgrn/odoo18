from odoo import fields, models

from .hr_payslip import BASIC_ABOVE_DEFAULT, BASIC_ABOVE_PARAM


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    india_basic_percent_above = fields.Float(
        string='Basic Salary % of Monthly CTC above the Threshold (India)', default=BASIC_ABOVE_DEFAULT,
        config_parameter=BASIC_ABOVE_PARAM,
        help="Monthly CTC above the threshold: Basic Salary = this % of the Monthly CTC, on the contract and "
             "the payslip. Up to the threshold the % below the threshold (70% of the Wage) stays. The PF is "
             "still taken on the PF wage cap (25,000) when the Basic is above it.")

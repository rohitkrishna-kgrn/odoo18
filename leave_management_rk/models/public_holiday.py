from odoo import models, fields, api


class PublicHoliday(models.Model):
    _name = 'public.holiday'
    _description = 'Public Holiday'
    _order = 'date desc'

    name = fields.Char(string='Holiday Name')
    date = fields.Date(string='Date', required=True)
    country = fields.Selection(
        [('india', 'India'), ('dubai', 'Dubai')], string='Country',
        help="Leave empty for a holiday of both countries. Payroll and the weekly-off rules "
             "only use the holidays of the employee's own country (Leave Location).")
    month = fields.Selection([
        ('01', 'January'), ('02', 'February'), ('03', 'March'), ('04', 'April'),
        ('05', 'May'), ('06', 'June'), ('07', 'July'), ('08', 'August'),
        ('09', 'September'), ('10', 'October'), ('11', 'November'), ('12', 'December'),
    ], compute='_compute_month', store=True)

    @api.depends('date')
    def _compute_month(self):
        for record in self:
            record.month = record.date.strftime('%m') if record.date else False

    @api.model
    def _country_domain(self, country):
        """Holidays of one country: its own plus the ones of both countries (no country)."""
        if not country:
            return []
        return ['|', ('country', '=', False), ('country', '=', country)]

    @api.model
    def _dates_for(self, country, date_from, date_to):
        """{date: holiday name} of a country between two dates."""
        holidays = self.sudo().search(
            [('date', '>=', date_from), ('date', '<=', date_to)] + self._country_domain(country))
        return {fields.Date.to_date(h.date): h.name or 'Public Holiday' for h in holidays}

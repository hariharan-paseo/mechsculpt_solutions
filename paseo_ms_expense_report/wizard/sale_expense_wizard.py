import base64
import re

from odoo import fields, models, _
from odoo.exceptions import ValidationError

from ..report.sale_expense_xlsx_builder import build_sale_expense_workbook


class PaseoMsSaleExpenseReportWizard(models.TransientModel):
    _name = 'paseo.ms.sale.expense.report.wizard'
    _description = 'Sale Expense Report Wizard'

    date_from = fields.Date(string='Start Date', required=True, default=fields.Date.context_today)
    date_to = fields.Date(string='End Date', required=True)
    partner_id = fields.Many2one(
        'res.partner', string='Customer', domain=[('customer_rank', '>', 0)])
    currency_id = fields.Many2one(
        'res.currency', string='Currency',
        default=lambda self: self.env.company.currency_id)

    file_data = fields.Binary(string='File', attachment=False, readonly=True)
    file_name = fields.Char(string='File Name')

    def action_download_report(self):
        self.ensure_one()
        if self.date_from > self.date_to:
            raise ValidationError(_("'Start Date' must be earlier than or equal to 'End Date'."))
        company = self.env.company
        address = ', '.join(filter(None, [
            company.street, company.street2, company.city,
            company.state_id.name, company.zip, company.country_id.name]))
        contact = ' | '.join(filter(None, [
            company.phone and _('Phone: %s') % company.phone,
            company.email and _('Email: %s') % company.email,
            company.website and _('Web: %s') % company.website,
            # company.company_registry and _('Reg. No: %s') % company.company_registry,
        ]))
        content = build_sale_expense_workbook(
            {'name': company.name or '', 'address': address, 'contact': contact,
             'logo': company.logo or False, 'currency': company.currency_id.name},
            {'date_from': self.date_from, 'date_to': self.date_to,
             'customer': self.partner_id.name, 'currency': self.currency_id.name})
        base = re.sub(r'[^\w\-]+', '_', company.name or 'Company').strip('_')
        self.write({'file_data': base64.b64encode(content).decode(),
                    'file_name': '%s_Sale_Expense_Report.xlsx' % base})
        return {
            'type': 'ir.actions.act_url',
            'url': '/web/content/?model=%s&id=%s&field=file_data&filename_field=file_name&download=true'
                   % (self._name, self.id),
            'target': 'self',
        }
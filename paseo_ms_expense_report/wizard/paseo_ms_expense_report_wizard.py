import base64
import re

from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError

from ..report.xlsx_builder import build_workbook


class PaseoMsExpenseReportWizard(models.TransientModel):
    _name = 'paseo.ms.expense.report.wizard'
    _description = 'Expense Tax Report Wizard'

    company_ids = fields.Many2many(
        'res.company', 'paseo_ms_expense_wiz_company_rel', 'wizard_id', 'company_id',
        string='Companies', required=True,
        default=lambda self: self.env.company)
    date_from = fields.Date(string='Start Date', required=True, default=fields.Date.context_today)
    date_to = fields.Date(string='To Date', required=True)
    product_ids = fields.Many2many(
        'product.product', 'paseo_ms_expense_wiz_product_rel', 'wizard_id', 'product_id',
        string='Cost Classification', domain=[('can_be_expensed', '=', True)])
    user_id = fields.Many2one(
        'res.users', string='Created By', default=lambda self: self.env.user)
    employee_id = fields.Many2one('hr.employee', string='Employee')
    analytic_account_id = fields.Many2one('account.analytic.account', string='Job Number')

    file_data = fields.Binary(string='File', attachment=False, readonly=True)
    file_name = fields.Char(string='File Name')

    @api.constrains('date_from', 'date_to')
    def _check_dates(self):
        for wiz in self:
            if wiz.date_from and wiz.date_to and wiz.date_from > wiz.date_to:
                raise ValidationError(_("'From Date' must be earlier than or equal to 'To Date'."))

    # ------------------------------------------------------------------
    # Data helpers
    # ------------------------------------------------------------------
    def _get_domain(self):
        self.ensure_one()
        domain = [
            ('company_id', 'in', self.company_ids.ids),
            ('date', '>=', self.date_from),
            ('date', '<=', self.date_to),
        ]
        if self.product_ids:
            domain.append(('product_id', 'in', self.product_ids.ids))
        if self.user_id:
            domain.append(('create_uid', '=', self.user_id.id))
        if self.employee_id:
            domain.append(('employee_id', '=', self.employee_id.id))
        return domain

    def _matches_analytic(self, expense):
        """Job number filter: the analytic account must appear in the distribution."""
        account_id = self.analytic_account_id.id
        keys = set()
        for key in (expense.analytic_distribution or {}):
            keys.update(int(k) for k in str(key).split(',') if k.strip().isdigit())
        return account_id in keys

    def _get_rows(self):
        self.ensure_one()
        expenses = self.env['hr.expense'].search(self._get_domain(), order='date, id')
        if self.analytic_account_id:
            expenses = expenses.filtered(self._matches_analytic)
        rows = []
        for exp in expenses:
            # Withholding tax (PPh) = taxes with a negative rate on the expense.
            wht_taxes = exp.tax_ids.filtered(lambda t: t.amount < 0)
            wht_rate = abs(sum(wht_taxes.mapped('amount'))) / 100.0
            voucher = exp.account_move_id.name or 'EXP/%05d' % exp.id
            vendor = exp.vendor_id.name or exp.employee_id.name or ''
            rows.append({
                'voucher': voucher,
                'date': exp.date,
                'classification': exp.product_id.display_name or '',
                'description': exp.name or '',
                'vendor': vendor,
                'fiscal_status': _('Withholding Applied') if wht_taxes else _('No Withholding'),
                'wht_label': ', '.join(wht_taxes.mapped('name')) or '-',
                'gross': exp.total_amount,  # company currency
                'wht_rate': wht_rate,
            })
        return rows

    def _get_company_info(self):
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
        return {
            'name': company.name or '',
            'address': address,
            'contact': contact,
            'logo': company.logo or False,  # base64 bytes
            'currency': company.currency_id.name or '',
        }

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _download_action(self, content, filename):
        self.write({'file_data': base64.b64encode(content).decode(), 'file_name': filename})
        return {
            'type': 'ir.actions.act_url',
            'url': '/web/content/?model=%s&id=%s&field=file_data&filename_field=file_name&download=true'
                   % (self._name, self.id),
            'target': 'self',
        }

    def _safe_name(self, suffix):
        base = re.sub(r'[^\w\-]+', '_', self.env.company.name or 'Company').strip('_')
        return '%s_%s.xlsx' % (base, suffix)

    def action_download_report(self):
        self.ensure_one()
        rows = self._get_rows()
        if not rows:
            raise UserError(_('No expenses found for the selected criteria.'))
        filters = {
            'companies': ', '.join(self.company_ids.mapped('name')),
            'date_from': self.date_from,
            'date_to': self.date_to,
            'classification': ', '.join(self.product_ids.mapped('display_name')) or _('All'),
            'created_by': self.user_id.name or _('All'),
            'employee': self.employee_id.name or _('All'),
            'job': self.analytic_account_id.display_name or _('All'),
        }
        content = build_workbook(
            self._get_company_info(), rows, filters=filters,
            generated_by=self.env.user.name, template=False)
        return self._download_action(content, self._safe_name('Expense_Tax_Report'))

    def action_download_template(self):
        self.ensure_one()
        content = build_workbook(self._get_company_info(), [], template=True)
        return self._download_action(content, self._safe_name('Expense_Tax_Template'))

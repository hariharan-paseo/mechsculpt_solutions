# -*- coding: utf-8 -*-
import base64
import re
from datetime import date, datetime, time

from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError

from ..report.expense_purchase_xlsx import build_workbook

GST_LABELS = {'gst': 'GST', 'non_gst': 'NON GST'}
PO_STATES = ('purchase', 'done')
EXPENSE_EXCLUDED_STATES = ('draft', 'refused')


def _quarter_of(day):
    return (day.month - 1) // 3 + 1


def _tax_rate(taxes):
    """Percent rate of the GST taxes (e.g. 9.0); 0 when there is no tax."""
    if not taxes:
        return 0.0
    rates = [t.amount for t in taxes.flatten_taxes_hierarchy()
             if t.amount_type == 'percent' and t.amount > 0]
    return max(rates or [0.0])


class PaseoMsExpensePurchaseReportWizard(models.TransientModel):
    _name = 'paseo.ms.expense.purchase.report.wizard'
    _description = 'Expense Purchase Report Wizard'

    company_id = fields.Many2one(
        'res.company', string='Company', required=True,
        default=lambda self: self.env.company,
        domain=lambda self: [('id', 'in', self.env.user.company_ids.ids)])
    currency_id = fields.Many2one(related='company_id.currency_id')

    period_type = fields.Selection(
        [('year', 'Year'), ('quarter', 'Quarter'), ('custom', 'Custom Dates')],
        string='Period', required=True, default='year')
    year = fields.Selection(
        selection='_get_year_selection', string='Year',
        default=lambda self: str(fields.Date.context_today(self).year))
    quarter = fields.Selection(
        [('1', 'Q1 (Jan - Mar)'), ('2', 'Q2 (Apr - Jun)'),
         ('3', 'Q3 (Jul - Sep)'), ('4', 'Q4 (Oct - Dec)')],
        string='Quarter',
        default=lambda self: str(_quarter_of(fields.Date.context_today(self))))
    date_from = fields.Date(
        string='From', compute='_compute_dates', store=True, readonly=False,
        precompute=True)
    date_to = fields.Date(
        string='To', compute='_compute_dates', store=True, readonly=False,
        precompute=True)

    user_id = fields.Many2one(
        'res.users', string='Created By',
        default=lambda self: self.env.user,
        help='Only records created by this user. Clear it to include everyone.')
    expense_category_ids = fields.Many2many(
        'product.product', 'paseo_ms_exp_pur_wiz_category_rel', 'wizard_id', 'product_id',
        string='Expense Categories',
        domain="[('can_be_expensed', '=', True), '|', ('company_id', '=', False), "
               "('company_id', '=', company_id)]",
        help='Expense categories (Expenses > Configuration > Expense Categories). '
             'Leave empty to include all.')
    report_type = fields.Selection(
        [('purchase', 'Purchase Only'), ('expense', 'Expense Only'),
         ('both', 'Purchase & Expenses')],
        string='Report Type', required=True, default='both')

    file_data = fields.Binary(string='File', attachment=False, readonly=True)
    file_name = fields.Char(string='File Name')

    # ------------------------------------------------------------------
    # Period handling
    # ------------------------------------------------------------------
    @api.model
    def _get_year_selection(self):
        this_year = fields.Date.context_today(self).year
        return [(str(y), str(y)) for y in range(this_year + 1, this_year - 7, -1)]

    @api.depends('period_type', 'year', 'quarter')
    def _compute_dates(self):
        today = fields.Date.context_today(self)
        for wiz in self:
            year = int(wiz.year or today.year)
            if wiz.period_type == 'year':
                wiz.date_from = date(year, 1, 1)
                wiz.date_to = date(year, 12, 31)
            elif wiz.period_type == 'quarter':
                q = int(wiz.quarter or _quarter_of(today))
                start = date(year, 3 * (q - 1) + 1, 1)
                end_month = 3 * q
                end = (date(year + 1, 1, 1) if end_month == 12
                       else date(year, end_month + 1, 1))
                wiz.date_from = start
                wiz.date_to = date.fromordinal(end.toordinal() - 1)
            else:
                # Custom: keep what the user typed, start from the current month.
                wiz.date_from = wiz.date_from or today.replace(day=1)
                wiz.date_to = wiz.date_to or today

    @api.constrains('date_from', 'date_to')
    def _check_dates(self):
        for wiz in self:
            if wiz.date_from and wiz.date_to and wiz.date_from > wiz.date_to:
                raise ValidationError(_("'From' date must be on or before the 'To' date."))

    # ------------------------------------------------------------------
    # Data
    # ------------------------------------------------------------------
    def _quarter_label(self, day):
        if not day:
            return ''
        label = 'Q%d' % _quarter_of(day)
        if self.date_from.year != self.date_to.year:
            label += '-%d' % day.year
        return label

    def _period_quarters(self):
        """Every GST filing quarter label in the selected period."""
        labels = []
        y, q = self.date_from.year, _quarter_of(self.date_from)
        while (y, q) <= (self.date_to.year, _quarter_of(self.date_to)):
            labels.append(self._quarter_label(date(y, 3 * (q - 1) + 1, 1)))
            q += 1
            if q > 4:
                y, q = y + 1, 1
        return labels

    def _summary_categories(self):
        """Selected categories, or every expense category of the company."""
        products = self.expense_category_ids
        if not products:
            products = self.env['product.product'].with_company(self.company_id).search([
                ('can_be_expensed', '=', True),
                '|', ('company_id', '=', False), ('company_id', '=', self.company_id.id),
            ])
        return sorted(set(products.mapped('display_name')), key=str.lower)

    def _purchase_rows(self):
        company = self.company_id
        domain = [
            ('company_id', '=', company.id),
            ('state', 'in', PO_STATES),
            ('date_order', '>=', datetime.combine(self.date_from, time.min)),
            ('date_order', '<=', datetime.combine(self.date_to, time.max)),
        ]
        if self.user_id:
            domain.append(('create_uid', '=', self.user_id.id))
        if self.expense_category_ids:
            domain.append(('expense_category_id', 'in', self.expense_category_ids.ids))
        orders = self.env['purchase.order'].with_company(company).search(
            domain, order='date_order, id')

        rows = []
        for po in orders:
            day = po.date_order.date() if po.date_order else False
            untaxed, tax = po.amount_untaxed, po.amount_tax
            if po.currency_id != company.currency_id:
                conv_date = day or fields.Date.context_today(self)
                untaxed = po.currency_id._convert(untaxed, company.currency_id, company, conv_date)
                tax = po.currency_id._convert(tax, company.currency_id, company, conv_date)
            lines = po.order_line.filtered(lambda l: not l.display_type)
            descriptions = [(l.name or l.product_id.display_name or '').split('\n')[0]
                            for l in lines]
            description = '; '.join(descriptions[:3])
            if len(descriptions) > 3:
                description += _(' (+%s more)', len(descriptions) - 3)
            partner = po.partner_id.commercial_partner_id
            line_tax_field = 'tax_ids' if 'tax_ids' in lines._fields else 'taxes_id'
            gst_rate = _tax_rate(lines.mapped(line_tax_field)) if tax else 0.0
            rows.append({
                'category': po.expense_category_id.display_name or '',
                'quarter': self._quarter_label(day),
                'gst_status': GST_LABELS.get(po.gst_status, ''),
                'buyer': po.purchase_person_id.name or '',
                'date': day,
                'invoice_no': po.partner_ref or '',
                'reference': po.name or '',
                'supplier': partner.name or '',
                'description': description,
                'reg_no': partner.vat or '',
                'untaxed': untaxed,
                'tax': tax,
                'gst_rate': gst_rate,
            })
        return rows

    def _expense_rows(self):
        company = self.company_id
        Expense = self.env['hr.expense'].with_company(company)
        domain = [
            ('company_id', '=', company.id),
            ('date', '>=', self.date_from),
            ('date', '<=', self.date_to),
        ]
        if 'state' in Expense._fields:
            domain.append(('state', 'not in', EXPENSE_EXCLUDED_STATES))
        if self.user_id:
            domain.append(('create_uid', '=', self.user_id.id))
        if self.expense_category_ids:
            domain.append(('product_id', 'in', self.expense_category_ids.ids))
        expenses = Expense.search(domain, order='date, id')

        fields_ = Expense._fields
        rows = []
        for exp in expenses:
            total = exp.total_amount or 0.0                      # company currency
            tax = exp.tax_amount if 'tax_amount' in fields_ else 0.0
            invoice_no = ''
            for fname in ('reference', 'check_no'):
                if fname in fields_ and exp[fname]:
                    invoice_no = exp[fname]
                    break
            reference = ''
            if 'account_move_id' in fields_ and exp.account_move_id:
                reference = exp.account_move_id.name or ''
            vendor = exp.vendor_id.commercial_partner_id if 'vendor_id' in fields_ else False
            gst_rate = _tax_rate(exp.tax_ids) if (tax and 'tax_ids' in fields_) else 0.0
            rows.append({
                'category': exp.product_id.display_name or '',
                'quarter': self._quarter_label(exp.date),
                'gst_status': GST_LABELS.get(exp.gst_status, ''),
                'buyer': exp.employee_id.name or '',
                'date': exp.date,
                'invoice_no': str(invoice_no),
                'reference': reference,
                'supplier': (vendor.name if vendor else '') or exp.employee_id.name or '',
                'description': exp.name or '',
                'reg_no': (vendor.vat if vendor else '') or '',
                'untaxed': total - tax,
                'tax': tax,
                'gst_rate': gst_rate,
            })
        return rows

    def _company_info(self):
        company = self.company_id
        address = ', '.join(filter(None, [
            company.street, company.street2, company.city, company.state_id.name,
            company.zip, company.country_id.name]))
        contact = '   |   '.join(filter(None, [
            company.phone and _('Phone: %s', company.phone),
            company.email and _('Email: %s', company.email),
            company.vat and _('GST Reg. No: %s', company.vat),
        ]))
        return {
            'name': company.name or '',
            'address': address,
            'contact': contact,
            'logo': company.logo or False,
            'currency': company.currency_id.name or '',
            'symbol': company.currency_id.symbol or '',
            # One GST rate per company: its default purchase tax.
            'gst_rate': _tax_rate(company.account_purchase_tax_id),
        }

    def _period_text(self):
        return '%s  -  %s' % (self.date_from.strftime('%d %b %Y'),
                              self.date_to.strftime('%d %b %Y'))

    def _filters_text(self):
        """Header info for the Excel: period (title band) + label/value boxes."""
        if self.period_type == 'year':
            period = _('Year %s', self.year)
        elif self.period_type == 'quarter':
            period = _('Q%(q)s %(y)s', q=self.quarter, y=self.year)
        else:
            period = _('Custom dates')
        now = fields.Datetime.context_timestamp(self, fields.Datetime.now())
        return {
            'period': self._period_text(),
            'items': [
                (_('Period'), period),
                (_('Report Type'), dict(self._fields['report_type'].selection)[self.report_type]),
                (_('Created By'), self.user_id.name or _('All users')),
                (_('Expense Categories'),
                 ', '.join(self.expense_category_ids.mapped('display_name')) or _('All')),
                (_('Currency'), self.company_id.currency_id.name or ''),
                (_('Generated'), _('%(date)s by %(user)s',
                                   date=now.strftime('%d %b %Y, %H:%M'),
                                   user=self.env.user.name)),
            ],
        }

    # ------------------------------------------------------------------
    # Action
    # ------------------------------------------------------------------
    def action_download_xlsx(self):
        self.ensure_one()
        sections = []
        purchase_rows = (self._purchase_rows()
                         if self.report_type in ('purchase', 'both') else [])
        expense_rows = (self._expense_rows()
                        if self.report_type in ('expense', 'both') else [])
        if self.report_type == 'both':
            # 1. combined sheet with a TYPE column after SNO
            rows = ([dict(r, type=_('Purchase')) for r in purchase_rows]
                    + [dict(r, type=_('Expense')) for r in expense_rows])
            rows.sort(key=lambda r: (r['date'] or date.min, r['type']))
            sections.append({
                'sheet': 'Purchase & Expense', 'label': _('Purchase & Expense'),
                'title': _('Purchase & Expense Register'),
                'rows': rows, 'show_type': True,
            })
        if self.report_type in ('purchase', 'both'):
            sections.append({
                'sheet': 'Purchase', 'label': _('Purchase'),
                'title': _('Purchase Register'), 'rows': purchase_rows,
            })
        if self.report_type in ('expense', 'both'):
            sections.append({
                'sheet': 'Expense', 'label': _('Expense'),
                'title': _('Expense Register'), 'rows': expense_rows,
            })
        if not any(s['rows'] for s in sections):
            raise UserError(_('No purchases or expenses found for the selected filters.'))

        content = build_workbook(
            self._company_info(), sections,
            filters_text=self._filters_text(),
            title=_('Expense Purchase Report'),
            categories=self._summary_categories(),
            quarters=self._period_quarters())

        company = re.sub(r'[^\w\-]+', '_', self.company_id.name or 'Company').strip('_')
        filename = '%s_Expense_Purchase_Report_%s_%s.xlsx' % (
            company, self.date_from.strftime('%Y%m%d'), self.date_to.strftime('%Y%m%d'))
        self.write({'file_data': base64.b64encode(content).decode(), 'file_name': filename})
        return {
            'type': 'ir.actions.act_url',
            'url': '/web/content/?model=%s&id=%s&field=file_data&filename_field=file_name'
                   '&download=true' % (self._name, self.id),
            'target': 'self',
        }

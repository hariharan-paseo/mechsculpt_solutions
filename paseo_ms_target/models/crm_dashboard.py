from collections import defaultdict
from datetime import timedelta

from markupsafe import Markup, escape

from odoo import api, fields, models
from odoo.tools import date_utils, format_amount
from odoo.tools.misc import format_date

PERIODS = [
    ('today', 'Today'),
    ('this_week', 'This week'),
    ('this_month', 'This month'),
    ('last_month', 'Last month'),
    ('this_quarter', 'This quarter'),
    ('this_year', 'This year'),
    ('last_year', 'Last year'),
    ('all', 'All time'),
    ('custom', 'Custom'),
]

SALES_SOURCES = [
    ('rfq', 'From RFQs'),
    ('all', 'All sales'),
]

EXPENSE_APPROVED_STATES = ['approved', 'posted', 'in_payment', 'paid']

KPI_FIELDS = [
    # leads
    'lead_total_count', 'lead_count', 'opportunity_count', 'open_count',
    'won_count', 'lost_count', 'conversion_rate', 'win_rate',
    'pipeline_revenue', 'won_revenue',
    # sales
    'quotation_count', 'quotation_amount', 'sale_count', 'sale_amount',
    # invoices
    'invoice_count', 'refund_count', 'invoice_amount', 'invoice_paid_amount',
    'invoice_due_amount', 'invoice_paid_count',
    # expenses
    'expense_count', 'expense_amount', 'expense_approved_amount',
    'expense_to_approve_count', 'expense_refused_count',
]

# filter fields shared with the CRM report wizard
CRM_FILTER_FIELDS = ['company_ids', 'employee_id', 'team_id', 'period', 'date_from', 'date_to', 'sales_source']

# every field filled by the single dashboard compute (one pass over the data)
DASHBOARD_FIELDS = KPI_FIELDS + [
    'average_deal_size', 'average_days_in_pipeline', 'period_comparison_text', 'period_comparison_detail',
    'top_salesperson_html', 'recent_deals_html', 'glance_html', 'summary_html', 'lost_reason_summary_html',
    'company_split_html', 'show_company_split',
]

# rate (0..1) -> tone used by the dashboard, the Excel and the PDF
RATE_TONES = [(0.75, 'success'), (0.5, 'info'), (0.25, 'warning'), (0.0, 'danger')]


# amounts summed per company line (By Company), each line in its company's currency
COMPANY_SUMS = ('leads', 'won', 'lost', 'orders', 'sales', 'invoiced', 'collected', 'due', 'expenses')


def company_totals(rows, main_currency=None):
    """One total per currency for the By Company lines (amounts are never added across currencies)."""
    totals = {}
    for row in rows:
        total = totals.setdefault(row['currency'].id, dict({key: 0 for key in COMPANY_SUMS}, currency=row['currency']))
        for key in COMPANY_SUMS:
            total[key] += row[key]
    result = sorted(totals.values(), key=lambda t: (t['currency'] != main_currency, t['currency'].name))
    for total in result:
        closed = total['won'] + total['lost']
        total['win_rate'] = total['won'] / closed if closed else 0.0
    return result


def rate_tone(rate):
    for limit, tone in RATE_TONES:
        if (rate or 0.0) >= limit:
            return tone
    return 'danger'


def rate_label(rate):
    return {'success': 'Excellent', 'info': 'Good', 'warning': 'Fair', 'danger': 'Low'}[rate_tone(rate)]


class PaseoCrmDashboard(models.Model):
    _name = 'paseo.crm.dashboard'
    _description = 'Paseo CRM Dashboard'
    _rec_name = 'name'

    name = fields.Char(default='CRM Dashboard', required=True)
    user_id = fields.Many2one(
        'res.users', string='Owner', required=True, index=True,
        default=lambda self: self.env.user, ondelete='cascade')

    # ------------------------------------------------------------------
    # Filters
    # ------------------------------------------------------------------
    employee_id = fields.Many2one(
        'hr.employee', string='Sales Person',
        domain="[('is_crm_salesperson', '=', True)]",
        help='Leave empty to see the figures of all sales persons.')
    team_id = fields.Many2one('crm.team', string='Sales Team')
    period = fields.Selection(PERIODS, default='this_month', required=True)
    date_from = fields.Date(compute='_compute_dates', store=True, readonly=False)
    date_to = fields.Date(compute='_compute_dates', store=True, readonly=False)
    company_ids = fields.Many2many(
        'res.company', 'paseo_crm_dashboard_company_rel', 'dashboard_id', 'company_id',
        string='Companies', default=lambda self: self.env.companies,
        help='Starts with the companies selected in the company switcher. '
             'Remove some to narrow the figures; only switcher companies can be added.')
    sales_source = fields.Selection(
        SALES_SOURCES, string='Count Sales', default='rfq', required=True,
        help='From RFQs: only sales orders and invoices generated from a CRM opportunity. '
             'All sales: every confirmed order and posted invoice.')
    only_from_leads = fields.Boolean(
        string='Only Sales coming from Leads', compute='_compute_only_from_leads', store=True,
        help='Technical: True when "Count Sales" is "From RFQs".')
    date_from_label = fields.Char(compute='_compute_period_label')
    date_to_label = fields.Char(compute='_compute_period_label')

    # ------------------------------------------------------------------
    # Context information (top-right company switcher)
    # ------------------------------------------------------------------
    currency_id = fields.Many2one('res.currency', compute='_compute_context_info')
    company_names = fields.Char(string='Companies', compute='_compute_context_info')
    warning_message = fields.Char(compute='_compute_context_info')
    currency_note = fields.Char(compute='_compute_context_info')
    period_label = fields.Char(compute='_compute_period_label')

    # ------------------------------------------------------------------
    # KPIs
    # ------------------------------------------------------------------
    lead_total_count = fields.Integer('Leads Generated', compute='_compute_dashboard')
    lead_count = fields.Integer('Leads', compute='_compute_dashboard')
    opportunity_count = fields.Integer('Opportunities', compute='_compute_dashboard')
    open_count = fields.Integer('In Progress', compute='_compute_dashboard')
    won_count = fields.Integer('Won', compute='_compute_dashboard')
    lost_count = fields.Integer('Rejected / Lost', compute='_compute_dashboard')
    conversion_rate = fields.Float('Conversion Rate', compute='_compute_dashboard')
    win_rate = fields.Float('Win Rate', compute='_compute_dashboard')
    pipeline_revenue = fields.Monetary('Open Pipeline', compute='_compute_dashboard')
    won_revenue = fields.Monetary('Won Revenue', compute='_compute_dashboard')

    quotation_count = fields.Integer('Quotations', compute='_compute_dashboard')
    quotation_amount = fields.Monetary('Quotation Amount', compute='_compute_dashboard')
    sale_count = fields.Integer('Sales Orders', compute='_compute_dashboard')
    sale_amount = fields.Monetary('Sales Amount', compute='_compute_dashboard')

    invoice_count = fields.Integer('Invoices', compute='_compute_dashboard')
    refund_count = fields.Integer('Credit Notes', compute='_compute_dashboard')
    invoice_amount = fields.Monetary('Invoiced', compute='_compute_dashboard')
    invoice_paid_amount = fields.Monetary('Paid', compute='_compute_dashboard')
    invoice_due_amount = fields.Monetary('Due', compute='_compute_dashboard')
    invoice_paid_count = fields.Integer('Paid Invoices', compute='_compute_dashboard')

    expense_count = fields.Integer('Expenses', compute='_compute_dashboard')
    expense_amount = fields.Monetary('Expense Amount', compute='_compute_dashboard')
    expense_approved_amount = fields.Monetary('Approved Expenses', compute='_compute_dashboard')
    expense_to_approve_count = fields.Integer('Expenses to Approve', compute='_compute_dashboard')
    expense_refused_count = fields.Integer('Refused Expenses', compute='_compute_dashboard')

    summary_html = fields.Html('Sales Person Summary', compute='_compute_dashboard', sanitize=False)
    conversion_rate_class = fields.Char(compute='_compute_rate_classes')
    win_rate_class = fields.Char(compute='_compute_rate_classes')

    # Additional sales insights
    average_deal_size = fields.Monetary(
        string='Average Deal Size', compute='_compute_dashboard')
    average_days_in_pipeline = fields.Float(
        string='Average Days in Pipeline', compute='_compute_dashboard')
    period_comparison_text = fields.Char(
        string='vs Last Period', compute='_compute_dashboard')
    period_comparison_detail = fields.Char(
        string='Period Comparison Detail', compute='_compute_dashboard')
    top_salesperson_html = fields.Html(
        string='Top Salesperson', compute='_compute_dashboard', sanitize=False)
    recent_deals_html = fields.Html(
        string='Recent Won/Lost Deals', compute='_compute_dashboard', sanitize=False)
    company_split_html = fields.Html(
        string='By Company', compute='_compute_dashboard', sanitize=False)
    show_company_split = fields.Boolean(compute='_compute_dashboard')
    glance_html = fields.Html(
        string='At a Glance', compute='_compute_dashboard', sanitize=False)
    custom_date_range = fields.Char(
        string='Selected Date Range', compute='_compute_custom_date_range')
    lost_reason_summary_html = fields.Html(
        string='Lost Reason Summary',
        compute='_compute_dashboard',
        sanitize=False,
    )

    # ------------------------------------------------------------------
    # Small helpers
    # ------------------------------------------------------------------
    def _paseo_money(self, amount, currency=None):
        return format_amount(self.env, amount or 0.0, currency or self.env.company.currency_id)

    def _paseo_empty(self, message):
        return Markup('<p class="o_paseo_empty_state">%s</p>') % escape(message)

    def _get_rate_class(self, rate):
        return {
            'danger': 'o_paseo_rate_low',
            'warning': 'o_paseo_rate_medium',
            'info': 'o_paseo_rate_good',
            'success': 'o_paseo_rate_excellent',
        }[rate_tone(rate if (rate or 0) <= 1 else rate / 100.0)]

    @api.depends('conversion_rate', 'win_rate')
    def _compute_rate_classes(self):
        for rec in self:
            rec.conversion_rate_class = rec._get_rate_class(rec.conversion_rate)
            rec.win_rate_class = rec._get_rate_class(rec.win_rate)

    # ------------------------------------------------------------------
    # Opening the dashboard (one record per user)
    # ------------------------------------------------------------------
    @api.model
    def action_open_dashboard(self):
        dashboard = self.search([('user_id', '=', self.env.uid)], limit=1)
        if not dashboard:
            dashboard = self.create({'user_id': self.env.uid})
        # the company filter starts from the company switcher every time the dashboard opens
        vals = {'company_ids': [(6, 0, self.env.companies.ids)]}
        if dashboard.employee_id and dashboard.employee_id.sudo().company_id not in self.env.companies:
            vals['employee_id'] = False
        dashboard.write(vals)
        if dashboard.period != 'custom':
            # refresh rolling periods ("this month" etc.) every time it opens
            dashboard._compute_dates()
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._('CRM Dashboard'),
            'res_model': self._name,
            'res_id': dashboard.id,
            'view_mode': 'form',
            'views': [(self.env.ref('paseo_ms_target.paseo_crm_dashboard_view_form').id, 'form')],
            'target': 'current',
        }

    def action_refresh(self):
        """Saving + reloading the record recomputes every KPI."""
        return True

    def action_clear_filters(self):
        """Reset the dashboard filters to the default period and all salespeople."""
        self.ensure_one()
        self.write({
            'company_ids': [(6, 0, self.env.companies.ids)],
            'employee_id': False,
            'team_id': False,
            'period': 'this_month',
            'sales_source': 'rfq',
        })
        self._compute_dates()
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    # ------------------------------------------------------------------
    # Computes
    # ------------------------------------------------------------------
    @api.depends('period')
    def _compute_dates(self):
        today = fields.Date.context_today(self)
        for rec in self:
            period = rec.period
            if period == 'custom':
                if not rec.date_from and not rec.date_to:
                    rec.date_from, rec.date_to = date_utils.get_month(today)
                continue
            if period == 'today':
                rec.date_from = rec.date_to = today
            elif period == 'this_week':
                rec.date_from = date_utils.start_of(today, 'week')
                rec.date_to = date_utils.end_of(today, 'week')
            elif period == 'this_month':
                rec.date_from, rec.date_to = date_utils.get_month(today)
            elif period == 'last_month':
                rec.date_from, rec.date_to = date_utils.get_month(date_utils.subtract(today, months=1))
            elif period == 'this_quarter':
                rec.date_from, rec.date_to = date_utils.get_quarter(today)
            elif period == 'this_year':
                rec.date_from = date_utils.start_of(today, 'year')
                rec.date_to = date_utils.end_of(today, 'year')
            elif period == 'last_year':
                last = date_utils.subtract(today, years=1)
                rec.date_from = date_utils.start_of(last, 'year')
                rec.date_to = date_utils.end_of(last, 'year')
            else:  # all
                rec.date_from = rec.date_to = False

    @api.depends('period', 'date_from', 'date_to')
    def _compute_period_label(self):
        labels = dict(self._fields['period']._description_selection(self.env))
        for rec in self:
            label = labels.get(rec.period, '')
            if rec.date_from and rec.date_to:
                if rec.date_from == rec.date_to:
                    dates = fields.Date.to_string(rec.date_from)
                else:
                    dates = '%s → %s' % (fields.Date.to_string(rec.date_from), fields.Date.to_string(rec.date_to))
                rec.period_label = '%s · %s' % (label, dates) if rec.period != 'custom' else dates
            else:
                rec.period_label = label
            rec.date_from_label = format_date(self.env, rec.date_from, date_format='dd MMM y') if rec.date_from else ''
            rec.date_to_label = format_date(self.env, rec.date_to, date_format='dd MMM y') if rec.date_to else ''

    @api.depends('sales_source')
    def _compute_only_from_leads(self):
        for rec in self:
            rec.only_from_leads = rec.sales_source != 'all'

    @api.depends('employee_id', 'company_ids')
    @api.depends_context('allowed_company_ids', 'uid')
    def _compute_context_info(self):
        for rec in self:
            env = rec._paseo_ctx().env
            companies = env.companies
            rec.currency_id = env.company.currency_id
            rec.company_names = ', '.join(companies.mapped('name'))
            rec.warning_message = False
            currencies = companies.currency_id
            rec.currency_note = self.env._(
                'The selected companies use different currencies (%(currencies)s): totals and charts are '
                'converted to %(main)s; By Company shows each company in its own currency.',
                currencies=', '.join(sorted(currencies.mapped('name'))), main=env.company.currency_id.name,
            ) if len(currencies) > 1 else False
            if rec.employee_id and rec.employee_id.sudo().company_id not in companies:
                rec.warning_message = self.env._(
                    'The selected sales person belongs to %(company)s, which is not in the selected '
                    'companies. Figures are shown for all sales persons.',
                    company=rec.employee_id.sudo().company_id.name)

    @api.depends('company_ids', 'employee_id', 'team_id', 'date_from', 'date_to', 'only_from_leads')
    @api.depends_context('allowed_company_ids', 'uid')
    def _compute_dashboard(self):
        """Every KPI and section in one pass, evaluated for the selected companies."""
        for rec in self:
            values = rec._paseo_ctx()._paseo_dashboard_values()
            for fname in DASHBOARD_FIELDS:
                rec[fname] = values.get(fname) or (False if fname.endswith(('_html', '_text', '_detail')) else 0)

    @api.depends('date_from', 'date_to', 'period')
    def _compute_custom_date_range(self):
        for rec in self:
            if rec.period == 'custom' and rec.date_from and rec.date_to:
                rec.custom_date_range = '%s – %s' % (
                    fields.Date.to_string(rec.date_from),
                    fields.Date.to_string(rec.date_to))
            else:
                rec.custom_date_range = False

    # ------------------------------------------------------------------
    # Selected companies
    # ------------------------------------------------------------------
    def _paseo_company_ids(self):
        """Selected companies among those enabled in the company switcher,
        current company first. Empty selection = all switcher companies.
        """
        self.ensure_one()
        allowed = set(self.env.companies.ids)
        ids = [cid for cid in self.company_ids.ids if cid in allowed]
        if not ids:
            return self.env.companies.ids
        current = self.env.company.id
        if current in ids:
            ids.remove(current)
            ids.insert(0, current)
        return ids

    def _paseo_ctx(self):
        """This dashboard evaluated as if only the selected companies were active
        (domains, record rules and the reporting currency all follow)."""
        self.ensure_one()
        return self.with_context(allowed_company_ids=self._paseo_company_ids())

    # ------------------------------------------------------------------
    # Domain helpers
    # ------------------------------------------------------------------
    def _paseo_employee(self):
        """Selected employee, ignored when outside the active companies."""
        employee = self.employee_id
        if employee and employee.sudo().company_id not in self.env.companies:
            return self.env['hr.employee']
        return employee

    def _paseo_date_domain(self, field_name, is_datetime=False):
        domain = []
        if self.date_from:
            start = fields.Datetime.to_string(fields.Datetime.to_datetime(self.date_from)) \
                if is_datetime else fields.Date.to_string(self.date_from)
            domain.append((field_name, '>=', start))
        if self.date_to:
            if is_datetime:
                end = fields.Datetime.to_datetime(self.date_to) + timedelta(days=1)
                domain.append((field_name, '<', fields.Datetime.to_string(end)))
            else:
                domain.append((field_name, '<=', fields.Date.to_string(self.date_to)))
        return domain

    def _paseo_lead_domain(self):
        company_ids = self.env.companies.ids
        domain = ['|', ('company_id', '=', False), ('company_id', 'in', company_ids)]
        domain += self._paseo_date_domain('create_date', is_datetime=True)
        employee = self._paseo_employee()
        if employee:
            domain.append(('sales_employee_id', '=', employee.id))
        if self.team_id:
            domain.append(('team_id', '=', self.team_id.id))
        return domain

    def _paseo_lost_lead_domain(self):
        """Lost leads for summary + drill-down (inactive lost records)."""
        return self._paseo_lead_domain() + [
            ('won_status', '=', 'lost'),
            ('active', '=', False),
        ]

    def _paseo_sale_domain(self):
        domain = [('company_id', 'in', self.env.companies.ids)]
        domain += self._paseo_date_domain('date_order', is_datetime=True)
        employee = self._paseo_employee()
        if employee:
            domain.append(('sales_employee_id', '=', employee.id))
        if self.team_id:
            domain.append(('team_id', '=', self.team_id.id))
        if self.only_from_leads:
            domain.append(('opportunity_id', '!=', False))
        return domain

    def _paseo_invoice_domain(self):
        domain = [
            ('company_id', 'in', self.env.companies.ids),
            ('move_type', 'in', ('out_invoice', 'out_refund')),
            ('state', '=', 'posted'),
        ]
        domain += self._paseo_date_domain('invoice_date')
        employee = self._paseo_employee()
        if employee:
            domain.append(('sales_employee_id', '=', employee.id))
        if self.team_id:
            domain.append(('team_id', '=', self.team_id.id))
        if self.only_from_leads:
            domain.append(('invoice_line_ids.sale_line_ids.order_id.opportunity_id', '!=', False))
        return domain

    def _paseo_expense_domain(self):
        domain = [('company_id', 'in', self.env.companies.ids)]
        domain += self._paseo_date_domain('date')
        employee = self._paseo_employee()
        if employee:
            domain.append(('employee_id', '=', employee.id))
        else:
            domain.append(('employee_id.is_crm_salesperson', '=', True))
            if self.team_id:
                domain.append(('employee_id.user_id', 'in', self.team_id.member_ids.ids))
        return domain

    def _paseo_domain_with_dates(self, domain, field_name, date_from, date_to,
                                 is_datetime=False):
        """Replace the date clauses for one field without changing the dashboard."""
        result = [term for term in domain
                  if not (isinstance(term, (tuple, list)) and term and term[0] == field_name)]
        if date_from:
            start = (fields.Datetime.to_string(fields.Datetime.to_datetime(date_from))
                     if is_datetime else fields.Date.to_string(date_from))
            result.append((field_name, '>=', start))
        if date_to:
            if is_datetime:
                end = fields.Datetime.to_datetime(date_to) + timedelta(days=1)
                result.append((field_name, '<', fields.Datetime.to_string(end)))
            else:
                result.append((field_name, '<=', fields.Date.to_string(date_to)))
        return result

    # ------------------------------------------------------------------
    # Aggregation helper (multi-company / multi-currency aware)
    # ------------------------------------------------------------------
    def _paseo_aggregate(self, model, domain, amount_field=None, currency_field=None,
                         key_field=None, active_test=True, company_currency=False):
        """Count records and sum ``amount_field`` converted into the currency
        of the current company (the one on top of the company switcher), or into
        the currency of each record's company with ``company_currency``.

        :return: {key_id_or_False: {'count': int, 'amount': float}}
        """
        Model = self.env[model].with_context(active_test=active_test)
        result = defaultdict(lambda: {'count': 0, 'amount': 0.0})
        if not Model.browse().has_access('read'):
            # e.g. a salesperson without Accounting / Expense rights
            return result
        groupby = ([key_field] if key_field else []) \
            + (['company_id'] if key_field != 'company_id' else []) \
            + ([currency_field] if currency_field else [])
        aggregates = ['__count'] + ([f'{amount_field}:sum'] if amount_field else [])
        target = self.env.company.currency_id
        today = fields.Date.context_today(self)
        for row in Model._read_group(domain, groupby, aggregates):
            group = dict(zip(groupby, row))
            key = (group[key_field].id if group[key_field] else False) if key_field else False
            company = group['company_id'] or self.env.company
            currency = (group[currency_field] if currency_field else False) or company.currency_id
            count = row[len(groupby)]
            amount = (row[len(groupby) + 1] or 0.0) if amount_field else 0.0
            to_currency = company.currency_id if company_currency else target
            if amount and currency != to_currency:
                amount = currency._convert(amount, to_currency, company, today)
            result[key]['count'] += count
            result[key]['amount'] += amount
        return result

    def _paseo_lead_amount(self, lead):
        """Expected revenue of a lead (kept in its company currency) in the dashboard currency."""
        amount = lead.expected_revenue or 0.0
        currency = lead.company_currency or lead.company_id.currency_id or self.env.company.currency_id
        target = self.env.company.currency_id
        if amount and currency != target:
            amount = currency._convert(amount, target, lead.company_id or self.env.company,
                                       fields.Date.context_today(self))
        return amount

    def _paseo_total(self, *args, **kwargs):
        res = self._paseo_aggregate(*args, **kwargs)
        return res[False]['count'], res[False]['amount']

    # ------------------------------------------------------------------
    # KPI computation
    # ------------------------------------------------------------------
    def _paseo_get_kpi_values(self):
        self.ensure_one()
        vals = {}

        # ---- Leads / opportunities -------------------------------------
        lead_domain = self._paseo_lead_domain()
        lead_kw = {'active_test': False}
        vals['lead_total_count'], _dummy = self._paseo_total('crm.lead', lead_domain, **lead_kw)
        vals['lead_count'], _dummy = self._paseo_total('crm.lead', lead_domain + [('type', '=', 'lead')], **lead_kw)
        vals['opportunity_count'], _dummy = self._paseo_total(
            'crm.lead', lead_domain + [('type', '=', 'opportunity')], **lead_kw)
        vals['open_count'], vals['pipeline_revenue'] = self._paseo_total(
            'crm.lead', lead_domain + [('won_status', '=', 'pending'), ('active', '=', True)],
            amount_field='expected_revenue', **lead_kw)
        vals['won_count'], vals['won_revenue'] = self._paseo_total(
            'crm.lead', lead_domain + [('won_status', '=', 'won')], amount_field='expected_revenue', **lead_kw)
        vals['lost_count'], _dummy = self._paseo_total(
            'crm.lead', lead_domain + [('won_status', '=', 'lost')], **lead_kw)
        total = vals['lead_total_count']
        closed = vals['won_count'] + vals['lost_count']
        vals['conversion_rate'] = vals['won_count'] / total if total else 0.0
        vals['win_rate'] = vals['won_count'] / closed if closed else 0.0

        # ---- Quotations / sales orders --------------------------------
        sale_domain = self._paseo_sale_domain()
        vals['quotation_count'], vals['quotation_amount'] = self._paseo_total(
            'sale.order', sale_domain + [('state', 'in', ('draft', 'sent'))],
            amount_field='amount_total', currency_field='currency_id')
        vals['sale_count'], vals['sale_amount'] = self._paseo_total(
            'sale.order', sale_domain + [('state', '=', 'sale')],
            amount_field='amount_total', currency_field='currency_id')

        # ---- Invoices --------------------------------------------------
        inv_domain = self._paseo_invoice_domain()
        vals['invoice_count'], _dummy = self._paseo_total(
            'account.move', inv_domain + [('move_type', '=', 'out_invoice')])
        vals['refund_count'], _dummy = self._paseo_total(
            'account.move', inv_domain + [('move_type', '=', 'out_refund')])
        _count, vals['invoice_amount'] = self._paseo_total(
            'account.move', inv_domain, amount_field='amount_total_signed')
        _count, vals['invoice_due_amount'] = self._paseo_total(
            'account.move', inv_domain, amount_field='amount_residual_signed')
        vals['invoice_paid_amount'] = vals['invoice_amount'] - vals['invoice_due_amount']
        vals['invoice_paid_count'], _dummy = self._paseo_total(
            'account.move', inv_domain + [('move_type', '=', 'out_invoice'),
                                          ('payment_state', 'in', ('paid', 'in_payment'))])

        # ---- Expenses --------------------------------------------------
        exp_domain = self._paseo_expense_domain()
        vals['expense_count'], _dummy = self._paseo_total('hr.expense', exp_domain)
        _count, vals['expense_amount'] = self._paseo_total(
            'hr.expense', exp_domain + [('state', '!=', 'refused')], amount_field='total_amount')
        _count, vals['expense_approved_amount'] = self._paseo_total(
            'hr.expense', exp_domain + [('state', 'in', EXPENSE_APPROVED_STATES)], amount_field='total_amount')
        vals['expense_to_approve_count'], _dummy = self._paseo_total(
            'hr.expense', exp_domain + [('state', '=', 'submitted')])
        vals['expense_refused_count'], _dummy = self._paseo_total(
            'hr.expense', exp_domain + [('state', '=', 'refused')])
        return vals

    # ------------------------------------------------------------------
    # Data (shared by the dashboard, the Excel and the PDF report)
    # ------------------------------------------------------------------
    def _paseo_salesperson_rows(self):
        """One dict per sales person: leads, won, lost, orders, invoiced, expenses."""
        self.ensure_one()
        lead_domain = self._paseo_lead_domain()
        leads = self._paseo_aggregate('crm.lead', lead_domain, key_field='sales_employee_id', active_test=False)
        won = self._paseo_aggregate('crm.lead', lead_domain + [('won_status', '=', 'won')],
                                    key_field='sales_employee_id', active_test=False)
        lost = self._paseo_aggregate('crm.lead', lead_domain + [('won_status', '=', 'lost')],
                                     key_field='sales_employee_id', active_test=False)
        sales = self._paseo_aggregate('sale.order', self._paseo_sale_domain() + [('state', '=', 'sale')],
                                      amount_field='amount_untaxed', currency_field='currency_id',
                                      key_field='sales_employee_id')
        invoices = self._paseo_aggregate('account.move', self._paseo_invoice_domain(),
                                         amount_field='amount_total_signed', key_field='sales_employee_id')
        expenses = self._paseo_aggregate('hr.expense', self._paseo_expense_domain() + [('state', '!=', 'refused')],
                                         amount_field='total_amount', key_field='employee_id')

        keys = set(leads) | set(won) | set(lost) | set(sales) | set(invoices) | set(expenses)
        names = {emp.id: emp.name for emp in self.env['hr.employee'].sudo().browse([k for k in keys if k])}
        unassigned = self.env._('Unassigned')
        rows = []
        for key in keys:
            total = leads[key]['count']
            closed = won[key]['count'] + lost[key]['count']
            rows.append({
                'id': key,
                'name': names.get(key, unassigned),
                'leads': total,
                'won': won[key]['count'],
                'lost': lost[key]['count'],
                'conversion': won[key]['count'] / total if total else 0.0,
                'win_rate': won[key]['count'] / closed if closed else 0.0,
                'orders': sales[key]['count'],
                'sales': sales[key]['amount'],
                'invoices': invoices[key]['count'],
                'invoiced': invoices[key]['amount'],
                'expenses': expenses[key]['amount'],
            })
        rows.sort(key=lambda r: (-r['sales'], -r['won'], r['name']))
        return rows

    def _paseo_lost_reason_rows(self):
        """Lost leads grouped by reason, or ``None`` without CRM access."""
        self.ensure_one()
        Lead = self.env['crm.lead'].with_context(active_test=False)
        if not Lead.browse().has_access('read'):
            return None
        has_text = 'lost_reason_text' in Lead._fields
        buckets = {}
        for lead in Lead.search(self._paseo_lost_lead_domain()):
            text = (lead.lost_reason_text or '').strip() if has_text else ''
            if lead.lost_reason_id:
                key, label = ('id', lead.lost_reason_id.id), text or lead.lost_reason_id.name
            elif text:
                key, label = ('text', text), text
            else:
                key, label = ('none', False), self.env._('No reason')
            bucket = buckets.setdefault(key, {'label': label, 'count': 0, 'revenue': 0.0, 'lead_ids': []})
            bucket['count'] += 1
            bucket['revenue'] += self._paseo_lead_amount(lead)  # leads of several currencies
            bucket['lead_ids'].append(lead.id)
        total = sum(b['count'] for b in buckets.values())
        rows = sorted(buckets.values(), key=lambda b: (-b['count'], b['label']))
        for row in rows:
            row['share'] = row['count'] / total if total else 0.0
        return rows

    def _paseo_closed_deals(self, limit=5):
        """Latest won / lost opportunities of the period."""
        self.ensure_one()
        Lead = self.env['crm.lead'].with_context(active_test=False)
        if not Lead.browse().has_access('read'):
            return Lead
        return Lead.search(self._paseo_lead_domain() + [
            ('type', '=', 'opportunity'),
            ('won_status', 'in', ('won', 'lost')),
        ], order='write_date desc, id desc', limit=limit)

    def _paseo_open_opportunities(self, limit=None):
        self.ensure_one()
        Lead = self.env['crm.lead']
        if not Lead.browse().has_access('read'):
            return Lead
        return Lead.search(self._paseo_lead_domain() + [
            ('type', '=', 'opportunity'),
            ('won_status', '=', 'pending'),
            ('active', '=', True),
        ], order='expected_revenue desc, id desc', limit=limit)

    def _paseo_company_rows(self):
        """One dict per selected company: pipeline, sales, invoices and expenses."""
        self.ensure_one()
        lead_domain = self._paseo_lead_domain()
        kw = {'key_field': 'company_id', 'company_currency': True}  # each company in its own currency
        leads = self._paseo_aggregate('crm.lead', lead_domain, active_test=False, **kw)
        won = self._paseo_aggregate('crm.lead', lead_domain + [('won_status', '=', 'won')], active_test=False, **kw)
        lost = self._paseo_aggregate('crm.lead', lead_domain + [('won_status', '=', 'lost')], active_test=False, **kw)
        sales = self._paseo_aggregate('sale.order', self._paseo_sale_domain() + [('state', '=', 'sale')],
                                      amount_field='amount_total', currency_field='currency_id', **kw)
        invoice_domain = self._paseo_invoice_domain()
        invoiced = self._paseo_aggregate('account.move', invoice_domain, amount_field='amount_total_signed', **kw)
        due = self._paseo_aggregate('account.move', invoice_domain, amount_field='amount_residual_signed', **kw)
        expenses = self._paseo_aggregate('hr.expense', self._paseo_expense_domain() + [('state', '!=', 'refused')],
                                         amount_field='total_amount', **kw)
        rows = []
        for company in self.env.companies:
            cid = company.id
            closed = won[cid]['count'] + lost[cid]['count']
            rows.append({
                'id': cid,
                'name': company.name,
                'currency': company.currency_id,
                'leads': leads[cid]['count'],
                'won': won[cid]['count'],
                'lost': lost[cid]['count'],
                'win_rate': won[cid]['count'] / closed if closed else 0.0,
                'orders': sales[cid]['count'],
                'sales': sales[cid]['amount'],
                'invoiced': invoiced[cid]['amount'],
                'collected': invoiced[cid]['amount'] - due[cid]['amount'],
                'due': due[cid]['amount'],
                'expenses': expenses[cid]['amount'],
            })
        # leads without a company (shared) are listed once, apart
        if leads[False]['count']:
            closed = won[False]['count'] + lost[False]['count']
            rows.append({
                'id': False, 'name': self.env._('No company (shared leads)'),
                'currency': self.env.company.currency_id,
                'leads': leads[False]['count'], 'won': won[False]['count'], 'lost': lost[False]['count'],
                'win_rate': won[False]['count'] / closed if closed else 0.0,
                'orders': 0, 'sales': 0.0, 'invoiced': 0.0, 'collected': 0.0, 'due': 0.0, 'expenses': 0.0,
            })
        return rows

    def _paseo_render_company_split(self, rows):
        """One line per company, amounts in that company's currency; one total per currency."""
        money = self._paseo_money
        _ = self.env._

        def line(r, label=None, css=''):
            return Markup(
                '<tr%s><td class="o_paseo_salesperson_name">%s</td>'
                '<td class="text-end">%s</td><td class="text-end text-success">%s</td>'
                '<td class="text-end text-danger">%s</td>'
                '<td class="text-end"><span class="o_paseo_rate_pill o_paseo_rate_pill_%s">%.0f%%</span></td>'
                '<td class="text-end o_paseo_sales_amount">%s<div class="o_paseo_tgt_split_share">%s</div></td>'
                '<td class="text-end">%s</td><td class="text-end text-success">%s</td><td class="text-end">%s</td>'
                '<td class="text-end">%s</td></tr>'
            ) % (
                Markup(' class="%s"') % css if css else '', label or r['name'],
                r['leads'], r['won'], r['lost'], rate_tone(r['win_rate']), r['win_rate'] * 100.0,
                money(r['sales'], r['currency']), _('%s order(s)', r['orders']),
                money(r['invoiced'], r['currency']), money(r['collected'], r['currency']),
                money(r['due'], r['currency']), money(r['expenses'], r['currency']),
            )

        totals = company_totals(rows, self.env.company.currency_id)
        body = Markup('').join(line(r) for r in rows)
        footer = Markup('').join(
            line(t, _('Total') if len(totals) == 1 else _('Total %s', t['currency'].name), 'o_paseo_summary_total')
            for t in totals)
        labels = [(_('Company'), ''), (_('RFQs'), 'text-end'), (_('Won'), 'text-end'), (_('Lost'), 'text-end'),
                  (_('Win Rate'), 'text-end'), (_('Confirmed Sales'), 'text-end'), (_('Invoiced'), 'text-end'),
                  (_('Collected'), 'text-end'), (_('Outstanding'), 'text-end'), (_('Expenses'), 'text-end')]
        header = Markup('<thead><tr>%s</tr></thead>') % Markup('').join(
            Markup('<th class="%s">%s</th>') % (css, label) for label, css in labels)
        return Markup(
            '<div class="table-responsive"><table class="table table-sm table-hover o_paseo_summary_table">'
            '%s<tbody>%s</tbody><tfoot>%s</tfoot></table></div>'
        ) % (header, body, footer)

    def _paseo_period_comparison(self, current=0.0):
        """Confirmed sales (incl. tax, like the KPI) vs the previous period of equal length."""
        self.ensure_one()
        if not (self.date_from and self.date_to):
            return None
        days = (self.date_to - self.date_from).days + 1
        previous_to = self.date_from - timedelta(days=1)
        previous_from = previous_to - timedelta(days=days - 1)
        domain = self._paseo_domain_with_dates(
            self._paseo_sale_domain() + [('state', '=', 'sale')], 'date_order', previous_from, previous_to, True)
        _count, previous_amount = self._paseo_total(
            'sale.order', domain, amount_field='amount_total', currency_field='currency_id')
        current = current or 0.0
        change = (current - previous_amount) / abs(previous_amount) if previous_amount else None
        return {'from': previous_from, 'to': previous_to, 'previous': previous_amount,
                'current': current, 'change': change}

    def _paseo_average_days_open(self):
        Lead = self.env['crm.lead']
        if not Lead.browse().has_access('read'):
            return 0.0
        today = fields.Date.context_today(self)
        domain = self._paseo_lead_domain() + [
            ('type', '=', 'opportunity'), ('won_status', '=', 'pending'), ('active', '=', True)]
        # only the creation dates are read (no full records)
        ages = [max((today - lead.create_date.date()).days, 0)
                for lead in Lead.search_fetch(domain, ['create_date']) if lead.create_date]
        return sum(ages) / len(ages) if ages else 0.0

    # ------------------------------------------------------------------
    # Rendering (server side HTML, no JS)
    # ------------------------------------------------------------------
    def _paseo_render_summary(self, rows=None):
        self.ensure_one()
        rows = self._paseo_salesperson_rows() if rows is None else rows
        if not rows:
            return self._paseo_empty(self.env._('No data for the selected period.'))
        money = self._paseo_money
        body = []
        for rank, r in enumerate(rows, 1):
            tone = rate_tone(r['win_rate'])
            body.append(Markup(
                '<tr>'
                '<td><span class="o_paseo_rank_badge">%s</span></td>'
                '<td class="o_paseo_salesperson_name">%s</td>'
                '<td class="text-end">%s</td>'
                '<td class="text-end text-success">%s</td>'
                '<td class="text-end text-danger">%s</td>'
                '<td class="text-end"><span class="o_paseo_rate_pill o_paseo_rate_pill_%s">%.0f%%</span></td>'
                '<td class="text-end">%s</td>'
                '<td class="text-end o_paseo_sales_amount">%s</td>'
                '<td class="text-end">%s</td>'
                '<td class="text-end">%s</td>'
                '</tr>'
            ) % (
                rank, r['name'], r['leads'], r['won'], r['lost'], tone, r['win_rate'] * 100.0,
                r['orders'], money(r['sales']), money(r['invoiced']), money(r['expenses']),
            ))
        tot = {k: sum(r[k] for r in rows) for k in ('leads', 'won', 'lost', 'orders', 'sales', 'invoiced', 'expenses')}
        closed = tot['won'] + tot['lost']
        footer = Markup(
            '<tr class="o_paseo_summary_total"><td></td><td>%s</td><td class="text-end">%s</td>'
            '<td class="text-end">%s</td><td class="text-end">%s</td><td class="text-end">%.0f%%</td>'
            '<td class="text-end">%s</td><td class="text-end">%s</td><td class="text-end">%s</td>'
            '<td class="text-end">%s</td></tr>'
        ) % (
            self.env._('Total'), tot['leads'], tot['won'], tot['lost'],
            (tot['won'] / closed * 100.0) if closed else 0.0, tot['orders'],
            money(tot['sales']), money(tot['invoiced']), money(tot['expenses']),
        )
        labels = [('', ''), (self.env._('Sales Person'), ''), (self.env._('RFQs'), 'text-end'),
                  (self.env._('Won'), 'text-end'), (self.env._('Lost'), 'text-end'),
                  (self.env._('Win Rate'), 'text-end'), (self.env._('Orders'), 'text-end'),
                  (self.env._('Sales (untaxed)'), 'text-end'), (self.env._('Invoiced'), 'text-end'),
                  (self.env._('Expenses'), 'text-end')]
        header = Markup('<thead><tr>%s</tr></thead>') % Markup('').join(
            Markup('<th class="%s">%s</th>') % (css, label) for label, css in labels)
        return Markup(
            '<div class="table-responsive"><table class="table table-sm table-hover o_paseo_summary_table">'
            '%s<tbody>%s</tbody><tfoot>%s</tfoot></table></div>'
        ) % (header, Markup('').join(body), footer)

    def _paseo_render_lost_reason_summary(self):
        self.ensure_one()
        rows = self._paseo_lost_reason_rows()
        if rows is None:
            return self._paseo_empty(self.env._('No access to CRM leads.'))
        if not rows:
            return self._paseo_empty(self.env._('No lost leads for this period. 🎉'))
        body = Markup('').join(Markup(
            '<tr class="o_paseo_lost_reason_row">'
            '<td class="o_paseo_deal_name">%s'
            '<div class="o_paseo_share_bar"><span style="width: %.1f%%;"></span></div></td>'
            '<td class="text-end"><span class="o_paseo_rank_badge">%s</span></td>'
            '<td class="text-end o_paseo_deal_amount">%s</td>'
            '</tr>'
        ) % (r['label'], r['share'] * 100.0, r['count'], self._paseo_money(r['revenue'])) for r in rows)
        return Markup(
            '<div class="table-responsive o_paseo_insight_table">'
            '<table class="table table-sm table-hover">'
            '<thead><tr><th>%s</th><th class="text-end">%s</th><th class="text-end">%s</th></tr></thead>'
            '<tbody>%s</tbody></table></div>'
        ) % (self.env._('Reason'), self.env._('Count'), self.env._('Expected Revenue'), body)

    def _paseo_render_top_salespersons(self, rows):
        ranked = [r for r in rows if r['id'] and r['sales']][:5]
        if not ranked:
            return self._paseo_empty(self.env._('No sales data for this period.'))
        top = ranked[0]['sales'] or 1.0
        badges = {1: 'gold', 2: 'silver', 3: 'bronze'}
        body = Markup('').join(Markup(
            '<div class="o_paseo_tgt_top_row">'
            '<span class="o_paseo_rank_badge o_paseo_rank_%s">%s</span>'
            '<div class="o_paseo_tgt_top_body">'
            '<div class="o_paseo_tgt_top_name" title="%s">%s</div>'
            '<div class="o_paseo_tgt_top_amount"><b>%s</b> · %s</div>'
            '<div class="o_paseo_tgt_top_bar"><span class="o_paseo_tgt_bar_success" style="width: %.1f%%;"></span></div>'
            '</div></div>'
        ) % (
            badges.get(rank, 'other'), rank, r['name'], r['name'], self._paseo_money(r['sales']),
            self.env._('%s won', r['won']), r['sales'] / top * 100.0,
        ) for rank, r in enumerate(ranked, 1))
        return Markup('<div class="o_paseo_tgt_top_list">%s</div>') % body

    def _paseo_render_recent_deals(self, deals):
        if not deals:
            return self._paseo_empty(self.env._('No recent won/lost deals.'))
        body = []
        for lead in deals:
            is_won = lead.won_status == 'won'
            body.append(Markup(
                '<tr><td class="o_paseo_deal_name">%s<div class="o_paseo_deal_customer">%s</div></td>'
                '<td><span class="%s">%s</span></td>'
                '<td class="text-end o_paseo_deal_amount">%s</td></tr>'
            ) % (
                lead.name or '', lead.partner_id.name or '',
                'o_paseo_status_won' if is_won else 'o_paseo_status_lost',
                self.env._('Won') if is_won else self.env._('Lost'),
                self._paseo_money(self._paseo_lead_amount(lead)),
            ))
        return Markup(
            '<div class="table-responsive o_paseo_insight_table"><table class="table table-sm table-hover">'
            '<thead><tr><th>%s</th><th>%s</th><th class="text-end">%s</th></tr></thead>'
            '<tbody>%s</tbody></table></div>'
        ) % (self.env._('Opportunity'), self.env._('Status'), self.env._('Expected Revenue'), Markup('').join(body))

    def _paseo_render_glance(self, comparison, v):
        """Headline confirmed sales + four health indicators, in plain words."""
        _ = self.env._
        money = self._paseo_money
        if comparison and comparison['change'] is not None:
            change = comparison['change'] * 100.0
            trend = Markup('<span class="o_paseo_glance_trend o_paseo_glance_trend_%s">%s %.1f%%</span> %s') % (
                'up' if change >= 0 else 'down', '↑' if change >= 0 else '↓', abs(change),
                _('vs previous period (%s)', money(comparison['previous'])))
        elif comparison and comparison['current']:
            trend = Markup('<span class="o_paseo_glance_trend o_paseo_glance_trend_up">%s</span>') % _(
                '↑ New sales vs previous period')
        elif comparison:
            trend = Markup('<span class="o_paseo_glance_trend">%s</span>') % _('No sales in either period')
        else:
            trend = Markup('<span class="o_paseo_glance_trend">%s</span>') % _('All time')

        collected = v['invoice_paid_amount'] / v['invoice_amount'] if v['invoice_amount'] else 0.0
        stats = [
            (_('Conversion'), '%.0f%%' % (v['conversion_rate'] * 100.0), rate_tone(v['conversion_rate']),
             _('%(won)s won of %(total)s RFQs', won=v['won_count'], total=v['lead_total_count'])),
            (_('Win Rate'), '%.0f%%' % (v['win_rate'] * 100.0), rate_tone(v['win_rate']),
             _('%(won)s won · %(lost)s lost', won=v['won_count'], lost=v['lost_count'])),
            (_('Collected'), '%.0f%%' % (collected * 100.0), rate_tone(collected) if v['invoice_amount'] else 'muted',
             _('%s outstanding', money(v['invoice_due_amount']))),
            (_('Avg. Deal'), money(v['average_deal_size']), 'neutral',
             _('Open RFQs ≈ %s day(s) old', round(v['average_days_in_pipeline']))),
        ]
        stats_html = Markup('').join(Markup(
            '<div class="o_paseo_glance_stat o_paseo_glance_stat_%s">'
            '<div class="o_paseo_glance_stat_label">%s</div>'
            '<div class="o_paseo_glance_stat_value">%s</div>'
            '<div class="o_paseo_glance_stat_sub">%s</div></div>'
        ) % (tone, label, value, sub) for label, value, tone, sub in stats)
        return Markup(
            '<div class="o_paseo_glance">'
            '<div class="o_paseo_glance_main">'
            '<div class="o_paseo_glance_label">%s</div>'
            '<div class="o_paseo_glance_value">%s</div>'
            '<div class="o_paseo_glance_sub">%s</div>'
            '<div class="o_paseo_glance_meta">%s</div>'
            '</div>'
            '<div class="o_paseo_glance_stats">%s</div>'
            '</div>'
        ) % (
            _('Confirmed sales'), money(v['sale_amount']), trend,
            _('%(orders)s order(s) · %(quotes)s quotation(s) open worth %(quote_amount)s',
              orders=v['sale_count'], quotes=v['quotation_count'], quote_amount=money(v['quotation_amount'])),
            stats_html,
        )

    def _paseo_dashboard_values(self):
        """All dashboard values for the active (selected) companies, in one pass."""
        self.ensure_one()
        v = self._paseo_get_kpi_values()
        v['average_deal_size'] = v['won_revenue'] / v['won_count'] if v['won_count'] else 0.0
        v['average_days_in_pipeline'] = self._paseo_average_days_open()

        comparison = self._paseo_period_comparison(v['sale_amount'])
        v['period_comparison_text'] = self.env._('No comparison available')
        v['period_comparison_detail'] = False
        if comparison:
            if comparison['change'] is not None:
                change = comparison['change'] * 100.0
                v['period_comparison_text'] = '%s %.1f%% vs Last Period' % ('↑' if change >= 0 else '↓', abs(change))
            elif comparison['current']:
                v['period_comparison_text'] = self.env._('↑ New sales vs Last Period')
            else:
                v['period_comparison_text'] = self.env._('No sales in either period')
            v['period_comparison_detail'] = '%s: %s | %s: %s' % (
                self.env._('Current'), self._paseo_money(comparison['current']),
                self.env._('Previous'), self._paseo_money(comparison['previous']))

        rows = self._paseo_salesperson_rows()
        v['top_salesperson_html'] = self._paseo_render_top_salespersons(rows)
        v['summary_html'] = False if self._paseo_employee() else self._paseo_render_summary(rows)
        v['recent_deals_html'] = self._paseo_render_recent_deals(self._paseo_closed_deals(limit=5))
        v['lost_reason_summary_html'] = self._paseo_render_lost_reason_summary()
        v['glance_html'] = self._paseo_render_glance(comparison, v)
        # shown to every user working in more than one company (one line per selected company)
        v['show_company_split'] = len(self.env.user._get_company_ids()) > 1
        v['company_split_html'] = self._paseo_render_company_split(self._paseo_company_rows()) \
            if v['show_company_split'] else False
        return v

    # ------------------------------------------------------------------
    # Drill-down actions (buttons on the KPI cards)
    # ------------------------------------------------------------------
    def _paseo_action(self, name, model, domain, views, context=None):
        return {
            'type': 'ir.actions.act_window',
            'name': name,
            'res_model': model,
            'view_mode': ','.join(v[1] for v in views),
            'views': views,
            'domain': domain,
            'context': dict(context or {}, create=False),
            'target': 'current',
        }

    def action_view_leads(self):
        self.ensure_one()
        self = self._paseo_ctx()  # noqa: PLW0642 - domains for the selected companies
        kpi = self.env.context.get('paseo_kpi', 'all')
        extra = {
            'all': [],
            'lead': [('type', '=', 'lead')],
            'opportunity': [('type', '=', 'opportunity')],
            'open': [('won_status', '=', 'pending'), ('active', '=', True)],
            'won': [('won_status', '=', 'won')],
            'lost': [('won_status', '=', 'lost')],
        }.get(kpi, [])
        return self._paseo_action(
            self.env._('Leads'), 'crm.lead', self._paseo_lead_domain() + extra,
            [(False, 'list'), (False, 'kanban'), (False, 'form')], {'active_test': False})

    def action_view_lost_leads(self):
        self.ensure_one()
        self = self._paseo_ctx()  # noqa: PLW0642 - domains for the selected companies
        return self._paseo_action(
            self.env._('Lost Leads'), 'crm.lead', self._paseo_lost_lead_domain(),
            [(False, 'list'), (False, 'form')], {'active_test': False})

    def action_view_lost_by_reason(self):
        self.ensure_one()
        self = self._paseo_ctx()  # noqa: PLW0642 - domains for the selected companies
        domain = self._paseo_lost_lead_domain()
        reason_id = self.env.context.get('lost_reason_id')
        reason_text = self.env.context.get('lost_reason_text')
        reason_none = self.env.context.get('lost_reason_none')
        if reason_id:
            domain.append(('lost_reason_id', '=', int(reason_id)))
        elif reason_text:
            if 'lost_reason_text' in self.env['crm.lead']._fields:
                domain.append(('lost_reason_text', '=', reason_text))
        elif reason_none:
            domain.append(('lost_reason_id', '=', False))
            if 'lost_reason_text' in self.env['crm.lead']._fields:
                domain += ['|', ('lost_reason_text', '=', False), ('lost_reason_text', '=', '')]
        return self._paseo_action(
            self.env._('Lost Leads'), 'crm.lead', domain,
            [(False, 'list'), (False, 'form')], {'active_test': False})

    def action_view_sales(self):
        self.ensure_one()
        self = self._paseo_ctx()  # noqa: PLW0642 - domains for the selected companies
        kpi = self.env.context.get('paseo_kpi', 'sale')
        state = [('state', 'in', ('draft', 'sent'))] if kpi == 'quotation' else [('state', '=', 'sale')]
        name = self.env._('Quotations') if kpi == 'quotation' else self.env._('Sales Orders')
        return self._paseo_action(
            name, 'sale.order', self._paseo_sale_domain() + state,
            [(False, 'list'), (False, 'form')])

    def action_view_invoices(self):
        self.ensure_one()
        self = self._paseo_ctx()  # noqa: PLW0642 - domains for the selected companies
        kpi = self.env.context.get('paseo_kpi', 'all')
        extra = {
            'all': [],
            'invoice': [('move_type', '=', 'out_invoice')],
            'refund': [('move_type', '=', 'out_refund')],
            'paid': [('move_type', '=', 'out_invoice'), ('payment_state', 'in', ('paid', 'in_payment'))],
            'due': [('amount_residual', '!=', 0)],
        }.get(kpi, [])
        list_view = self.env.ref('account.view_out_invoice_tree', raise_if_not_found=False)
        return self._paseo_action(
            self.env._('Invoices'), 'account.move', self._paseo_invoice_domain() + extra,
            [(list_view.id if list_view else False, 'list'), (False, 'form')],
            {'default_move_type': 'out_invoice'})

    def action_view_expenses(self):
        self.ensure_one()
        self = self._paseo_ctx()  # noqa: PLW0642 - domains for the selected companies
        kpi = self.env.context.get('paseo_kpi', 'all')
        extra = {
            'all': [],
            'valid': [('state', '!=', 'refused')],
            'approved': [('state', 'in', EXPENSE_APPROVED_STATES)],
            'to_approve': [('state', '=', 'submitted')],
            'refused': [('state', '=', 'refused')],
        }.get(kpi, [])
        return self._paseo_action(
            self.env._('Expenses'), 'hr.expense', self._paseo_expense_domain() + extra,
            [(False, 'list'), (False, 'form')])

    # ------------------------------------------------------------------
    # Downloads (Excel / PDF of exactly what the dashboard shows)
    # ------------------------------------------------------------------
    def _paseo_report_wizard(self):
        self.ensure_one()
        return self.env['paseo.crm.report.wizard'].create({
            'company_ids': [(6, 0, self.company_ids.ids)],
            'employee_id': self.employee_id.id,
            'team_id': self.team_id.id,
            'period': self.period,
            'date_from': self.date_from,
            'date_to': self.date_to,
            'only_from_leads': self.only_from_leads,
        })

    def action_download_xlsx(self):
        return self._paseo_report_wizard().action_download_xlsx()

    def action_download_pdf(self):
        return self._paseo_report_wizard().action_download_pdf()

    def action_open_report_wizard(self):
        self.ensure_one()
        wizard = self._paseo_report_wizard()
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._('Download CRM Report'),
            'res_model': wizard._name,
            'res_id': wizard.id,
            'view_mode': 'form',
            'views': [(False, 'form')],
            'target': 'new',
        }

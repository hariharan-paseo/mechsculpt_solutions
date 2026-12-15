from collections import defaultdict
from datetime import date, timedelta

from dateutil.relativedelta import relativedelta
from markupsafe import Markup, escape

from odoo import Command, api, fields, models
from odoo.fields import Domain
from odoo.tools import date_utils, format_amount
from odoo.tools.misc import format_date

from .sale_employee_target import BASIS_MODELS

PERIOD_TYPES = [
    ('month', 'Month'),
    ('quarter', 'Quarter'),
    ('year', 'Year'),
]
PERIOD_MONTHS = {'month': 1, 'quarter': 3, 'year': 12}

COMPARE_TO = [
    ('previous', 'Previous period'),
    ('last_year', 'Same period last year'),
    ('month', 'Previous month'),
    ('quarter', 'Previous quarter'),
    ('year', 'Previous financial year'),
    ('none', 'No comparison'),
]

# status key -> css class (labels are translated in _paseo_status_label)
STATUS_CLASSES = {
    'achieved': 'o_paseo_tgt_status_achieved',
    'on_track': 'o_paseo_tgt_status_on_track',
    'behind': 'o_paseo_tgt_status_behind',
    'at_risk': 'o_paseo_tgt_status_at_risk',
    'missed': 'o_paseo_tgt_status_at_risk',
    'upcoming': 'o_paseo_tgt_status_upcoming',
    'no_target': 'o_paseo_tgt_status_upcoming',
}

STATUS_FILTERS = [
    ('all', 'All'),
    ('achieved', 'Achieved'),
    ('on_track', 'On Track'),
    ('behind', 'Behind / At Risk'),
]
# status filter -> row statuses it shows
STATUS_GROUPS = {
    'achieved': {'achieved'},
    'on_track': {'on_track'},
    'behind': {'behind', 'at_risk', 'missed'},
}

DASHBOARD_FIELDS = [
    'has_targets', 'salesperson_field_missing',
    'target_amount', 'achieved_amount', 'balance_amount', 'is_exceeded', 'achievement_rate',
    'salesperson_count', 'reached_count', 'on_track_count', 'behind_count',
    'prev_achieved_amount', 'comparison_text',
    'is_running', 'days_total', 'days_elapsed', 'days_left',
    'expected_amount', 'required_per_day', 'pace_rate',
    'achievement_card_html', 'top_performers_html', 'highlights_html',
    'leaderboard_html', 'trend_html', 'team_html', 'show_team_summary',
    'summary_html', 'overall_status', 'shown_count',
    'company_split_html', 'show_company_split', 'shared_target_note', 'currency_note',
]

# filter fields shared with the report wizard
FILTER_FIELDS = ['period_type', 'year', 'month', 'quarter', 'basis', 'employee_id', 'team_id',
                 'include_draft', 'company_ids', 'compare_to', 'status_filter']


def company_lines(data, rows):
    """Company-wise attainment as flat lines: one line per company, sales person and target currency.

    Amounts stay in the currency set on the target (no conversion). The target is set for one or more
    companies and stays whole on each line; achieved is what the sales person sold in that company.
    Returns (lines, totals) with one total per currency."""
    ids = {r['id'] for r in rows}
    lines = [line for line in data.get('company_split', [])
             if line['emp_id'] in ids and (line['target'] > 0 or line['achieved'])]
    split_targets = data.get('split_targets', {})
    totals = {}
    for line in lines:
        cur = line['currency']
        total = totals.setdefault(cur.id, {'currency': cur, 'target': 0.0, 'achieved': 0.0, 'employees': set()})
        total['achieved'] += line['achieved']
        if line['emp_id'] not in total['employees']:
            # a shared target appears on each of its company lines: count it once
            total['employees'].add(line['emp_id'])
            total['target'] += split_targets.get((line['emp_id'], cur.id), 0.0)
    main = data.get('currency')
    result = sorted(totals.values(), key=lambda t: (t['currency'] != main, t['currency'].name))
    for total in result:
        total.pop('employees')
        total['rate'] = total['achieved'] / total['target'] if total['target'] else 0.0
    return lines, result


class PaseoTargetDashboard(models.Model):
    _name = 'paseo.target.dashboard'
    _description = 'Paseo Target Dashboard'
    _rec_name = 'name'

    name = fields.Char(default='Target Dashboard', required=True)
    user_id = fields.Many2one(
        'res.users', string='Owner', required=True, index=True,
        default=lambda self: self.env.user, ondelete='cascade')

    # ------------------------------------------------------------------
    # Filters
    # ------------------------------------------------------------------
    period_type = fields.Selection(PERIOD_TYPES, string='View', default='month', required=True)
    year = fields.Selection('_selection_years', string='Financial Year', required=True,
                            default=lambda self: self._default_year())
    month = fields.Selection('_selection_months', string='Month', required=True,
                             default=lambda self: str(fields.Date.context_today(self).month))
    quarter = fields.Selection('_selection_quarters', string='Quarter', required=True,
                               default=lambda self: self._default_quarter())
    basis = fields.Selection(
        [('order', 'Orders'), ('invoice', 'Invoices')],
        string='Achievement From', default='order', required=True,
        help='Orders: confirmed sales orders. Invoices: posted invoices minus credit notes.')
    employee_id = fields.Many2one(
        'hr.employee', string='Sales Person',
        domain="[('is_crm_salesperson', '=', True)]",
        help='Leave empty to see every sales person with a target.')
    team_id = fields.Many2one('crm.team', string='Sales Team')
    include_draft = fields.Boolean(
        string='Include Draft Targets',
        help='By default only confirmed targets are shown.')

    # Multi-company filter (user can choose one or more companies)
    company_ids = fields.Many2many(
        'res.company',
        'paseo_target_dashboard_company_rel',
        'dashboard_id', 'company_id',
        string='Companies',
        default=lambda self: self.env.companies,
        help='Leave empty to use all companies you are allowed to see. '
             'Select specific companies to restrict the dashboard.')

    # Comparison period for "vs Prev" on leaderboard and comparison text
    compare_to = fields.Selection(
        COMPARE_TO, string='Compare With', default='previous', required=True,
        help='Which period the "vs" column and the comparison text refer to.')

    status_filter = fields.Selection(
        STATUS_FILTERS, string='Show', default='all', required=True,
        help='Filter the leaderboard by status.')
    show_advanced = fields.Boolean(
        string='Comparison & options', help='Show the comparison period and the draft targets option.')

    date_from = fields.Date(compute='_compute_dates', store=True)
    date_to = fields.Date(compute='_compute_dates', store=True)
    range_label = fields.Char(compute='_compute_labels')
    range_dates = fields.Char(compute='_compute_labels')
    prev_label = fields.Char(compute='_compute_labels')
    has_comparison = fields.Boolean(compute='_compute_labels')
    date_from_label = fields.Char(compute='_compute_labels')
    date_to_label = fields.Char(compute='_compute_labels')

    # ------------------------------------------------------------------
    # Context information (top-right company switcher)
    # ------------------------------------------------------------------
    display_currency_id = fields.Many2one(
        'res.currency', string='Show Amounts In',
        domain="[('active', '=', True)]",
        help='Currency for the totals, leaderboard and charts. Leave empty to follow the selected companies: '
             'their currency when they all use one, else the current company currency. '
             'Company-wise Attainment always shows each target in its own currency.')
    currency_id = fields.Many2one('res.currency', compute='_compute_context_info')
    company_names = fields.Char(string='Companies', compute='_compute_context_info')
    is_target_manager = fields.Boolean(compute='_compute_context_info')

    # ------------------------------------------------------------------
    # Figures (one compute = one pass over the data)
    # ------------------------------------------------------------------
    has_targets = fields.Boolean(compute='_compute_dashboard')
    salesperson_field_missing = fields.Boolean(compute='_compute_dashboard')
    target_amount = fields.Monetary('Target', compute='_compute_dashboard')
    achieved_amount = fields.Monetary('Achieved', compute='_compute_dashboard')
    balance_amount = fields.Monetary('Balance', compute='_compute_dashboard',
                                     help='Remaining amount, or amount above target when exceeded.')
    is_exceeded = fields.Boolean(compute='_compute_dashboard')
    achievement_rate = fields.Float('Achievement', compute='_compute_dashboard')
    salesperson_count = fields.Integer('Sales Persons', compute='_compute_dashboard')
    reached_count = fields.Integer('Reached Target', compute='_compute_dashboard')
    on_track_count = fields.Integer('On Track', compute='_compute_dashboard')
    behind_count = fields.Integer('Behind', compute='_compute_dashboard')
    prev_achieved_amount = fields.Monetary('Previous Period', compute='_compute_dashboard')
    comparison_text = fields.Char(compute='_compute_dashboard')

    is_running = fields.Boolean(compute='_compute_dashboard')
    days_total = fields.Integer(compute='_compute_dashboard')
    days_elapsed = fields.Integer(compute='_compute_dashboard')
    days_left = fields.Integer('Days Left', compute='_compute_dashboard')
    expected_amount = fields.Monetary('Expected by Today', compute='_compute_dashboard')
    required_per_day = fields.Monetary('Required per Day', compute='_compute_dashboard')
    pace_rate = fields.Float('Pace', compute='_compute_dashboard')

    achievement_card_html = fields.Html(compute='_compute_dashboard', sanitize=False)
    top_performers_html = fields.Html(compute='_compute_dashboard', sanitize=False)
    highlights_html = fields.Html(compute='_compute_dashboard', sanitize=False)
    leaderboard_html = fields.Html(compute='_compute_dashboard', sanitize=False)
    trend_html = fields.Html(compute='_compute_dashboard', sanitize=False)
    team_html = fields.Html(compute='_compute_dashboard', sanitize=False)
    show_team_summary = fields.Boolean(compute='_compute_dashboard')
    summary_html = fields.Html(compute='_compute_dashboard', sanitize=False)
    company_split_html = fields.Html(compute='_compute_dashboard', sanitize=False)
    show_company_split = fields.Boolean(compute='_compute_dashboard')
    shared_target_note = fields.Char(compute='_compute_dashboard')
    currency_note = fields.Char(compute='_compute_dashboard')
    overall_status = fields.Char(compute='_compute_dashboard')
    shown_count = fields.Integer(compute='_compute_dashboard')

    # ------------------------------------------------------------------
    # Fiscal calendar helpers
    # ------------------------------------------------------------------
    @api.model
    def _paseo_fiscal_year(self, year):
        """(start, end) of the fiscal year that starts in ``year``."""
        company = self.env.company
        last_month = int(company.fiscalyear_last_month or 12)
        last_day = company.fiscalyear_last_day or 31
        start_month = last_month % 12 + 1
        return date_utils.get_fiscal_year(date(year, start_month, 15), day=last_day, month=last_month)

    @api.model
    def _paseo_fiscal_year_of(self, day):
        """Start year of the fiscal year containing ``day``."""
        company = self.env.company
        fy_from, _fy_to = date_utils.get_fiscal_year(
            day, day=company.fiscalyear_last_day or 31, month=int(company.fiscalyear_last_month or 12))
        return fy_from.year

    @api.model
    def _paseo_year_label(self, year):
        fy_from, fy_to = self._paseo_fiscal_year(year)
        if fy_from.year == fy_to.year:
            return str(year)
        return 'FY %s-%s' % (fy_from.year, str(fy_to.year)[-2:])

    @api.model
    def _paseo_period_vals(self, day):
        """Filter values (year / month / quarter) selecting the periods containing ``day``."""
        year = self._paseo_fiscal_year_of(day)
        fy_from, _fy_to = self._paseo_fiscal_year(year)
        months = (day.year - fy_from.year) * 12 + day.month - fy_from.month
        quarter = min(max(months // 3 + 1, 1), 4)
        return {'year': str(year), 'month': str(day.month), 'quarter': str(quarter)}

    @api.model
    def _paseo_period_range(self, period_type, year, month, quarter):
        if not year:
            return False, False
        fy_from, fy_to = self._paseo_fiscal_year(int(year))
        if period_type == 'year':
            return fy_from, fy_to
        if period_type == 'quarter':
            q = int(quarter or 1)
            start = fy_from + relativedelta(months=3 * (q - 1))
            end = min(fy_from + relativedelta(months=3 * q) - timedelta(days=1), fy_to)
            return start, end
        offset = (int(month or 1) - fy_from.month) % 12
        start = date(fy_from.year, fy_from.month, 1) + relativedelta(months=offset)
        end = date_utils.end_of(start, 'month')
        return max(start, fy_from), min(end, fy_to)

    @api.model
    def _paseo_period_label(self, period_type, year, date_from, date_to, quarter=None):
        if not date_from:
            return ''
        if period_type == 'month':
            return format_date(self.env, date_from, date_format='MMMM y')
        span = '%s – %s' % (
            format_date(self.env, date_from, date_format='MMM y' if date_from.year != date_to.year else 'MMM'),
            format_date(self.env, date_to, date_format='MMM y'))
        if period_type == 'quarter':
            return 'Q%s %s (%s)' % (quarter, self._paseo_year_label(int(year)), span)
        return '%s (%s)' % (self._paseo_year_label(int(year)), span)

    # ------------------------------------------------------------------
    # Selections / defaults
    # ------------------------------------------------------------------
    @api.model
    def _selection_years(self):
        current = self._paseo_fiscal_year_of(fields.Date.context_today(self))
        return [(str(y), self._paseo_year_label(y)) for y in range(current + 3, current - 11, -1)]

    @api.model
    def _selection_months(self):
        start_month = int(self.env.company.fiscalyear_last_month or 12) % 12 + 1
        order = [(start_month + i - 1) % 12 + 1 for i in range(12)]
        return [(str(m), format_date(self.env, date(2000, m, 1), date_format='MMMM')) for m in order]

    @api.model
    def _selection_quarters(self):
        start_month = int(self.env.company.fiscalyear_last_month or 12) % 12 + 1
        result = []
        for q in range(4):
            first = date(2000, start_month, 1) + relativedelta(months=3 * q)
            last = first + relativedelta(months=2)
            result.append((str(q + 1), 'Q%s (%s – %s)' % (
                q + 1,
                format_date(self.env, first, date_format='MMM'),
                format_date(self.env, last, date_format='MMM'))))
        return result

    @api.model
    def _default_year(self):
        return self._paseo_period_vals(fields.Date.context_today(self))['year']

    @api.model
    def _default_quarter(self):
        return self._paseo_period_vals(fields.Date.context_today(self))['quarter']

    # ------------------------------------------------------------------
    # Opening / navigation
    # ------------------------------------------------------------------
    @api.model
    def action_open_dashboard(self):
        dashboard = self.search([('user_id', '=', self.env.uid)], limit=1)
        if not dashboard:
            dashboard = self.create({
                'user_id': self.env.uid,
                'company_ids': [(6, 0, self.env.companies.ids)],
            })
        vals = dashboard._paseo_period_vals(fields.Date.context_today(self))
        # Keep company_ids in sync with allowed companies when empty or outdated
        allowed = self.env.companies
        if not dashboard.company_ids:
            vals['company_ids'] = [(6, 0, allowed.ids)]
        else:
            # Drop companies the user can no longer access
            keep = dashboard.company_ids & allowed
            if keep != dashboard.company_ids:
                vals['company_ids'] = [(6, 0, keep.ids or allowed.ids)]
        if dashboard.employee_id and dashboard.employee_id.sudo().company_id not in allowed:
            vals['employee_id'] = False
        if not self.env.user.has_group('paseo_ms_target.group_target_admin'):
            # own-target users only see their own figures (record rules), no salesperson / team filter
            vals.update(employee_id=False, team_id=False)
        dashboard.write(vals)  # always open on the current period
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._('Target Dashboard'),
            'res_model': self._name,
            'res_id': dashboard.id,
            'view_mode': 'form',
            'views': [(self.env.ref('paseo_ms_target.paseo_target_dashboard_view_form').id, 'form')],
            'target': 'current',
        }

    def action_refresh(self):
        return True

    def action_previous_period(self):
        return self._paseo_shift(-1)

    def action_next_period(self):
        return self._paseo_shift(1)

    def action_current_period(self):
        self.ensure_one()
        self.write(self._paseo_period_vals(fields.Date.context_today(self)))
        return True

    def _paseo_shift(self, step):
        self.ensure_one()
        start = self.date_from or fields.Date.context_today(self)
        self.write(self._paseo_period_vals(start + relativedelta(months=step * PERIOD_MONTHS[self.period_type])))
        return True

    def action_clear_filters(self):
        self.ensure_one()
        vals = self._paseo_period_vals(fields.Date.context_today(self))
        vals.update(
            employee_id=False,
            team_id=False,
            period_type='month',
            basis='order',
            include_draft=False,
            compare_to='previous',
            status_filter='all',
            show_advanced=False,
            display_currency_id=False,
            company_ids=[(6, 0, self.env.companies.ids)],
        )
        self.write(vals)
        return True

    # ------------------------------------------------------------------
    # Simple computes
    # ------------------------------------------------------------------
    @api.depends('period_type', 'year', 'month', 'quarter')
    def _compute_dates(self):
        for rec in self:
            rec.date_from, rec.date_to = rec._paseo_period_range(
                rec.period_type, rec.year, rec.month, rec.quarter)

    @api.depends('period_type', 'year', 'quarter', 'date_from', 'date_to', 'compare_to')
    def _compute_labels(self):
        for rec in self:
            rec.range_label = rec._paseo_period_label(
                rec.period_type, rec.year, rec.date_from, rec.date_to, rec.quarter)
            rec.range_dates = '%s → %s' % (
                format_date(self.env, rec.date_from), format_date(self.env, rec.date_to)
            ) if rec.date_from else ''
            rec.date_from_label = format_date(self.env, rec.date_from, date_format='dd MMM y') if rec.date_from else ''
            rec.date_to_label = format_date(self.env, rec.date_to, date_format='dd MMM y') if rec.date_to else ''
            prev = rec._paseo_previous_range()
            rec.prev_label = prev[2] if prev else ''
            rec.has_comparison = bool(prev and prev[0])

    @api.depends('employee_id', 'company_ids', 'display_currency_id')
    @api.depends_context('allowed_company_ids')
    def _compute_context_info(self):
        companies = self.env.companies
        is_manager = self.env.user.has_group('paseo_ms_target.group_target_admin')
        for rec in self:
            rec.currency_id = rec._paseo_display_currency()
            # Prefer selected companies; fall back to allowed companies
            selected = rec.company_ids & companies if rec.company_ids else companies
            rec.company_names = ', '.join(selected.mapped('name')) if selected else ', '.join(companies.mapped('name'))
            rec.is_target_manager = is_manager

    def _paseo_display_currency(self):
        """Currency of the dashboard figures: the chosen one, else the currency of the selected
        companies when they all use the same one, else the current company currency."""
        self.ensure_one()
        if self.display_currency_id:
            return self.display_currency_id
        currencies = self._paseo_selected_companies().currency_id
        return currencies if len(currencies) == 1 else self.env.company.currency_id

    def _paseo_selected_companies(self):
        """Companies to use for data: selected ones intersected with allowed, or all allowed."""
        self.ensure_one()
        allowed = self.env.companies
        if self.company_ids:
            return self.company_ids & allowed or allowed
        return allowed

    def _paseo_previous_range(self):
        """(date_from, date_to, label) of the comparison period chosen by ``compare_to``."""
        self.ensure_one()
        if not self.date_from:
            return False
        compare = self.compare_to or 'previous'
        if compare == 'none':
            # no comparison: callers check p_from before using it
            return None, None, ''

        if compare == 'last_year':
            # Same dates, one year earlier (e.g. Nov 2026 vs Nov 2025)
            p_from = self.date_from - relativedelta(years=1)
            p_to = self.date_to - relativedelta(years=1)
            vals = self._paseo_period_vals(p_from)
            label = self._paseo_period_label(self.period_type, vals['year'], p_from, p_to, vals['quarter'])
            return p_from, p_to, label

        if compare == 'previous':
            # Same type, one step back (current behaviour)
            months = PERIOD_MONTHS[self.period_type]
            vals = self._paseo_period_vals(self.date_from - relativedelta(months=months))
            p_from, p_to = self._paseo_period_range(
                self.period_type, vals['year'], vals['month'], vals['quarter'])
            label = self._paseo_period_label(
                self.period_type, vals['year'], p_from, p_to, vals['quarter'])
            return p_from, p_to, label

        if compare == 'month':
            # Calendar month just before the selected period starts
            start = self.date_from - relativedelta(months=1)
            start = date(start.year, start.month, 1)
            end = date_utils.end_of(start, 'month')
            label = format_date(self.env, start, date_format='MMMM y')
            return start, end, label

        if compare == 'quarter':
            # Fiscal quarter just before the selected period starts
            vals = self._paseo_period_vals(self.date_from - relativedelta(months=3))
            p_from, p_to = self._paseo_period_range('quarter', vals['year'], vals['month'], vals['quarter'])
            label = self._paseo_period_label('quarter', vals['year'], p_from, p_to, vals['quarter'])
            return p_from, p_to, label

        if compare == 'year':
            # Fiscal year just before the selected period
            year = int(self.year) - 1 if self.year else self._paseo_fiscal_year_of(self.date_from) - 1
            p_from, p_to = self._paseo_period_range('year', str(year), None, None)
            label = self._paseo_period_label('year', str(year), p_from, p_to)
            return p_from, p_to, label

        return False

    # ------------------------------------------------------------------
    # Data helpers
    # ------------------------------------------------------------------
    def _paseo_line_domain(self, date_from, date_to):
        companies = self._paseo_selected_companies()
        domain = [
            # a target set for several companies is shown when any of them is selected
            ('target_id.company_ids', 'in', companies.ids),
            ('basis', '=', self.basis),
            ('date_from', '<=', date_to),
            ('date_to', '>=', date_from),
        ]
        if not self.include_draft:
            domain.append(('state', '=', 'confirmed'))
        if self.employee_id:
            domain.append(('employee_id', '=', self.employee_id.id))
        if self.team_id:
            domain.append(('team_id', '=', self.team_id.id))
        return domain

    def _paseo_daily_sales(self, companies, date_from, date_to, employees):
        """{employee id: [(day, company, document currency, amount), ...]} over the dates.

        Same sources and rules as the target periods (sale.employee.target.line), grouped by
        day, company and currency: ONE query per source, then any period, company set or
        currency is computed in memory (see ``_paseo_convert_daily``).
        """
        Line = self.env['sale.employee.target.line']
        result = defaultdict(list)
        for tz, emps in employees.sudo().grouped(lambda e: e.tz or 'UTC').items():
            model_name, field_name, domain = Line._get_source_domain(
                companies, self.basis, date_from, date_to, emps, tz)
            if domain is None:
                continue
            Source = self.env[model_name].sudo().with_context(tz=tz)
            if self.basis == 'order':
                groups = Source._read_group(
                    domain, [field_name, 'company_id', 'currency_id', 'date_order:day'], ['amount_untaxed:sum'])
                for employee, company, doc_currency, day, amount in groups:
                    result[employee.id].append(
                        (fields.Date.to_date(day), company, doc_currency or company.currency_id, amount))
            else:
                groups = Source._read_group(
                    domain, [field_name, 'company_id', 'invoice_date:day'], ['amount_untaxed_signed:sum'])
                for employee, company, day, amount in groups:
                    result[employee.id].append((fields.Date.to_date(day), company, company.currency_id, amount))
        return result

    @staticmethod
    def _paseo_convert_daily(sales, currency, rates, date_from=None, date_to=None):
        """{employee id: [(day, company id, amount in ``currency``)]}, rates cached in ``rates``."""
        result = {}
        for emp_id, items in sales.items():
            out = []
            for day, company, doc_currency, amount in items:
                if (date_from and day < date_from) or (date_to and day > date_to):
                    continue
                if doc_currency != currency:
                    key = (doc_currency.id, currency.id, company.id, day)
                    if key not in rates:
                        rates[key] = doc_currency._convert(1.0, currency, company, day, round=False)
                    amount *= rates[key]
                out.append((day, company.id, amount))
            result[emp_id] = out
        return result

    def _paseo_daily_achieved(self, companies, date_from, date_to, employees, currency):
        """{employee id: [(day, company id, amount in ``currency``), ...]} over the dates."""
        return self._paseo_convert_daily(
            self._paseo_daily_sales(companies, date_from, date_to, employees), currency, {})

    @staticmethod
    def _paseo_prorate(line_from, line_to, amount, date_from, date_to):
        """Part of ``amount`` (spread evenly on the line days) falling in the dates."""
        start, end = max(line_from, date_from), min(line_to, date_to)
        if start > end:
            return 0.0
        days = (line_to - line_from).days + 1
        return amount * ((end - start).days + 1) / days

    @staticmethod
    def _paseo_month_ranges(date_from, date_to):
        ranges = []
        start = date_from
        while start <= date_to:
            end = min(date_utils.end_of(start, 'month'), date_to)
            ranges.append((start, end))
            start = end + timedelta(days=1)
        return ranges

    def _paseo_status(self, target, achieved, expected, today):
        if target <= 0:
            return 'no_target'
        if achieved >= target:
            return 'achieved'
        if today < self.date_from:
            return 'upcoming'
        if today > self.date_to:
            return 'missed'
        if expected <= 0 or achieved >= expected:
            return 'on_track'
        return 'behind' if achieved >= expected * 0.8 else 'at_risk'

    def _paseo_status_label(self, status):
        return {
            'achieved': self.env._('Achieved'),
            'on_track': self.env._('On Track'),
            'behind': self.env._('Behind'),
            'at_risk': self.env._('At Risk'),
            'missed': self.env._('Missed'),
            'upcoming': self.env._('Upcoming'),
            'no_target': self.env._('No Target'),
        }[status]

    @staticmethod
    def _paseo_tone(rate):
        """Same colour scale as the CRM dashboard: 0-25 red, 25-50 orange, 50-75 blue, 75+ green."""
        if rate >= 0.75:
            return 'success'
        if rate >= 0.5:
            return 'info'
        if rate >= 0.25:
            return 'warning'
        return 'danger'

    # ------------------------------------------------------------------
    # Main compute
    # ------------------------------------------------------------------
    @api.depends('date_from', 'date_to', 'period_type', 'year', 'quarter', 'basis',
                 'employee_id', 'team_id', 'include_draft', 'company_ids', 'compare_to',
                 'status_filter', 'display_currency_id')
    @api.depends_context('allowed_company_ids')
    def _compute_dashboard(self):
        for rec in self:
            values = rec._paseo_get_dashboard_values()
            for fname in DASHBOARD_FIELDS:
                rec[fname] = values.get(fname, False)

    def _paseo_compute_data(self):
        """Raw figures of the dashboard (one pass over the data).

        Shared by the dashboard rendering and the Excel / PDF report, so both
        always show exactly the same numbers.  Returns ``None`` when nothing can
        be computed (missing period, no access, ...).
        """
        self.ensure_one()
        if not (self.date_from and self.date_to and self.basis and self.year):
            return None
        prev = self._paseo_previous_range()
        if not prev:
            return None
        Line = self.env['sale.employee.target.line']
        if not Line.browse().has_access('read'):
            return None

        currency = self._paseo_display_currency()
        today = fields.Date.context_today(self)
        d_from, d_to = self.date_from, self.date_to
        fy_from, fy_to = self._paseo_fiscal_year(int(self.year))
        p_from, p_to = prev[0], prev[1]
        q_from, q_to = min(fy_from, p_from or d_from, d_from), max(fy_to, d_to)
        months = self._paseo_month_ranges(fy_from, fy_to)
        month_index = {(m_from.year, m_from.month): i for i, (m_from, _m_to) in enumerate(months)}
        running_to = min(today, d_to)

        # record rules decide WHICH lines (own targets only for "Own Target" users);
        # sudo only to read their related names (team, company, ...)
        lines = Line.search(self._paseo_line_domain(q_from, q_to)).sudo()

        # target / achieved per employee for the period, the previous period and each month
        emp = defaultdict(lambda: {'target': 0.0, 'achieved': 0.0, 'expected': 0.0,
                                   'prev_target': 0.0, 'prev_achieved': 0.0, 'teams': set(),
                                   'in_range': False, 'by_company': defaultdict(float),
                                   'companies': set(), 'target_companies': set()})
        teams = defaultdict(lambda: {'target': 0.0, 'achieved': 0.0, 'employees': set()})
        trend_target = [0.0] * len(months)
        trend_achieved = [0.0] * len(months)

        selected = self._paseo_selected_companies()
        selected_ids = set(selected.ids)
        # one query for every figure below; conversions are cached
        sales = self._paseo_daily_sales(selected, q_from, q_to, lines.employee_id) if lines else {}
        rates = {}
        daily = self._paseo_convert_daily(sales, currency, rates)
        shared_targets = False  # a target also covers companies that are not selected
        company_names = {c.id: c.name for c in lines.company_ids}
        company_order = {cid: i for i, cid in enumerate(selected.ids)}

        # company-wise attainment, in the currency of each target (no conversion):
        # sales of the selected period counted in every target currency used
        target_currencies = lines.currency_id | currency if lines else currency
        daily_native = {cur.id: (daily if cur == currency else self._paseo_convert_daily(
            sales, cur, rates, d_from, d_to)) for cur in target_currencies}
        split = defaultdict(lambda: {'target': 0.0, 'achieved': 0.0, 'target_companies': set()})
        split_targets = defaultdict(float)  # (employee, currency) -> target counted once per target

        for line in lines:
            # the target amount stays whole (one target shared by its companies);
            # only sales of its companies that are selected count as achieved
            rate = 1.0
            if line.currency_id and line.currency_id != currency:
                rate = line.currency_id._convert(1.0, currency, line.company_id, today, round=False)
            line_companies = set(line.company_ids.ids) & selected_ids
            if set(line.company_ids.ids) - selected_ids:
                shared_targets = True
            l_from, l_to, l_amount = line.date_from, line.date_to, line.target_amount * rate
            emp_id = line.employee_id.id
            data = emp[emp_id]
            in_range = l_from <= d_to and l_to >= d_from
            tgt = self._paseo_prorate(l_from, l_to, l_amount, d_from, d_to)
            data['target'] += tgt
            if p_from:
                data['prev_target'] += self._paseo_prorate(l_from, l_to, l_amount, p_from, p_to)
            if in_range:
                data['in_range'] = True
                data['companies'] |= line_companies
                data['target_companies'] |= set(line.company_ids.ids)
                if line.team_id:
                    data['teams'].add(line.team_id.name)
                if d_from <= running_to:
                    data['expected'] += self._paseo_prorate(l_from, l_to, l_amount, d_from, running_to)
            for i, (m_from, m_to) in enumerate(months):
                trend_target[i] += self._paseo_prorate(l_from, l_to, l_amount, m_from, m_to)

            line_achieved = 0.0
            for day, company_id, amount in daily.get(emp_id, ()):
                if company_id not in line_companies or not (l_from <= day <= l_to):
                    continue  # only the target's companies and days count, like the target periods
                if d_from <= day <= d_to:
                    data['achieved'] += amount
                    data['by_company'][company_id] += amount
                    line_achieved += amount
                if p_from and p_from <= day <= p_to:
                    data['prev_achieved'] += amount
                idx = month_index.get((day.year, day.month))
                if idx is not None and fy_from <= day <= fy_to:
                    trend_achieved[idx] += amount
            if in_range and line_companies:
                line_currency = line.currency_id or currency
                native_target = self._paseo_prorate(l_from, l_to, line.target_amount, d_from, d_to)
                split_targets[(emp_id, line_currency.id)] += native_target
                for cid in line_companies:
                    cell = split[(cid, emp_id, line_currency.id)]
                    cell['target'] += native_target
                    cell['target_companies'] |= set(line.company_ids.ids)
                for day, company_id, amount in daily_native.get(line_currency.id, {}).get(emp_id, ()):
                    if company_id in line_companies and max(l_from, d_from) <= day <= min(l_to, d_to):
                        split[(company_id, emp_id, line_currency.id)]['achieved'] += amount
            if in_range:
                team = teams[line.team_id.name if line.team_id else False]
                team['target'] += tgt
                team['achieved'] += line_achieved
                team['employees'].add(emp_id)

        # pace of a period in progress
        days_total = (d_to - d_from).days + 1
        is_running = d_from <= today <= d_to
        elapsed = (today - d_from).days + 1 if is_running else 0
        left = (d_to - today).days + 1 if is_running else 0

        rows = []
        names = {e.id: e.name for e in self.env['hr.employee'].sudo().browse(list(emp))}
        for emp_id, data in emp.items():
            if not data['in_range']:
                continue
            target, achieved = data['target'], data['achieved']
            prev_achieved = data['prev_achieved']
            rows.append({
                'id': emp_id,
                'name': names.get(emp_id, ''),
                'teams': ', '.join(sorted(data['teams'])),
                'target': target,
                'achieved': achieved,
                'balance': target - achieved,
                'rate': achieved / target if target else 0.0,
                'expected': data['expected'],
                'prev_target': data['prev_target'],
                'prev_achieved': prev_achieved,
                'change': (achieved - prev_achieved) / abs(prev_achieved) if prev_achieved else None,
                'status': self._paseo_status(target, achieved, data['expected'], today),
                'by_company': dict(data['by_company']),
                'companies': data['companies'],
                # every company of the target (selected or not), for the company chips
                'target_companies': [(cid, company_names.get(cid, '')) for cid in sorted(
                    data['target_companies'], key=lambda c: (c not in selected_ids, company_names.get(c, '')))],
            })
        rows.sort(key=lambda r: (r['target'] <= 0, -r['rate'], -r['achieved'], r['name']))

        currencies = {cur.id: cur for cur in target_currencies}
        company_split = []
        for (cid, emp_id, cur_id), cell in split.items():
            target_for = sorted(cell['target_companies'],
                                key=lambda c: (c not in selected_ids, company_names.get(c, '')))
            company_split.append({
                'company_id': cid,
                'company': company_names.get(cid, ''),
                'emp_id': emp_id,
                'name': names.get(emp_id, ''),
                'currency': currencies[cur_id],
                'target': cell['target'],
                'achieved': cell['achieved'],
                'rate': cell['achieved'] / cell['target'] if cell['target'] else 0.0,
                'target_for': ', '.join(company_names.get(c, '') for c in target_for),
            })
        company_split.sort(key=lambda l: (company_order.get(l['company_id'], 999), -l['rate'], l['name']))
        for rank, row in enumerate(rows, 1):
            row['rank'] = rank

        total_target = sum(r['target'] for r in rows)
        total_achieved = sum(r['achieved'] for r in rows)
        total_expected = sum(r['expected'] for r in rows)
        total_prev = sum(r['prev_achieved'] for r in rows)
        total_prev_target = sum(r['prev_target'] for r in rows)
        totals = {
            'target': total_target,
            'achieved': total_achieved,
            'balance': total_target - total_achieved,
            'expected': total_expected,
            'prev_achieved': total_prev,
            'prev_target': total_prev_target,
            'rate': total_achieved / total_target if total_target else 0.0,
            'change': (total_achieved - total_prev) / abs(total_prev) if total_prev else None,
            'status': self._paseo_status(total_target, total_achieved, total_expected, today),
            'count': len(rows),
            'reached': sum(1 for r in rows if r['status'] == 'achieved'),
            'on_track': sum(1 for r in rows if r['status'] == 'on_track'),
            'behind': sum(1 for r in rows if r['status'] in STATUS_GROUPS['behind']),
        }
        pace = {
            'is_running': is_running,
            'days_total': days_total,
            'days_elapsed': elapsed,
            'days_left': left,
            'expected': total_expected if is_running else 0.0,
            'required_per_day': max(total_target - total_achieved, 0.0) / left if left else 0.0,
            'pace_rate': total_achieved / total_expected if is_running and total_expected else 0.0,
            'time_rate': (elapsed / days_total if is_running else (1.0 if today > d_to else 0.0)),
        }
        return {
            'currency': currency,
            'today': today,
            'date_from': d_from,
            'date_to': d_to,
            'prev': prev,
            'rows': rows,
            'totals': totals,
            'pace': pace,
            'months': months,
            'trend_target': trend_target,
            'trend_achieved': trend_achieved,
            'teams': {k: v for k, v in teams.items() if v['employees']},
            'company_split': company_split,
            'split_targets': dict(split_targets),
            # every currency the shown targets are set in
            'target_currencies': target_currencies,
            # companies of the shown targets, in the order of the company filter
            'companies': [(c.id, c.name) for c in selected
                          if any(c.id in r['companies'] for r in rows)],
            'shared_targets': shared_targets,
        }

    def _paseo_filter_rows(self, rows):
        """Rows shown for the selected status filter (ranks are kept)."""
        statuses = STATUS_GROUPS.get(self.status_filter or 'all')
        if not statuses:
            return rows
        return [r for r in rows if r['status'] in statuses]

    def _paseo_comparison_text(self, data):
        totals, prev, today = data['totals'], data['prev'], data['today']
        if not prev[0]:
            return self.env._('No comparison')
        if today < data['date_from']:
            return self.env._('Starts in %s day(s)', (data['date_from'] - today).days)
        if not totals['prev_target'] and not totals['prev_achieved']:
            return self.env._('No target in %s', prev[2])
        if totals['prev_achieved']:
            change = totals['change'] * 100.0
            return '%s %.1f%% vs %s' % ('↑' if change >= 0 else '↓', abs(change), prev[2])
        if totals['achieved']:
            return self.env._('↑ New sales vs %s', prev[2])
        return self.env._('No sales vs %s', prev[2])

    def _paseo_get_dashboard_values(self):
        self.ensure_one()
        vals = {fname: 0 for fname in DASHBOARD_FIELDS}
        vals.update({fname: False for fname in DASHBOARD_FIELDS if fname.endswith('_html')})
        vals['comparison_text'] = False
        vals['overall_status'] = False
        vals['shared_target_note'] = False  # a Char set to 0 would show a "0" alert
        vals['currency_note'] = False
        if not (self.date_from and self.date_to and self.basis and self.year):
            return vals

        vals['salesperson_field_missing'] = not self.env['sale.employee.target']._get_salesperson_field(
            BASIS_MODELS[self.basis])

        data = self._paseo_compute_data()
        if not data:
            return vals

        currency = data['currency']
        rows, totals, pace, prev = data['rows'], data['totals'], data['pace'], data['prev']
        shown = self._paseo_filter_rows(rows)

        vals.update({
            'has_targets': bool(rows),
            'target_amount': totals['target'],
            'achieved_amount': totals['achieved'],
            'balance_amount': abs(totals['balance']),
            'is_exceeded': totals['achieved'] > totals['target'] and totals['target'] > 0,
            'achievement_rate': totals['rate'],
            'salesperson_count': totals['count'],
            'reached_count': totals['reached'],
            'on_track_count': totals['on_track'],
            'behind_count': totals['behind'],
            'prev_achieved_amount': totals['prev_achieved'],
            'comparison_text': self._paseo_comparison_text(data),
            'overall_status': totals['status'],
            'shown_count': len(shown),
            'days_total': pace['days_total'],
        })
        if pace['is_running']:
            vals.update({
                'is_running': True,
                'days_elapsed': pace['days_elapsed'],
                'days_left': pace['days_left'],
                'expected_amount': pace['expected'],
                'required_per_day': pace['required_per_day'],
                'pace_rate': pace['pace_rate'],
            })

        vals['summary_html'] = self._paseo_render_summary(data)
        vals['achievement_card_html'] = self._paseo_render_achievement_card(totals['rate'], totals['target'])
        vals['top_performers_html'] = self._paseo_render_top_performers(rows, currency)
        vals['highlights_html'] = self._paseo_render_highlights(rows, currency)
        vals['leaderboard_html'] = self._paseo_render_leaderboard(
            shown, currency, pace['is_running'], prev[2], filtered=len(shown) != len(rows), compare=bool(prev[0]))
        vals['trend_html'] = self._paseo_render_trend(
            data['months'], data['trend_target'], data['trend_achieved'], currency)
        real_teams = data['teams']
        companies = data['companies']
        # always shown: what each sales person sold in each company of his target (one or more)
        vals['show_company_split'] = bool(companies)
        vals['company_split_html'] = self._paseo_render_company_split(data, shown) \
            if vals['show_company_split'] else False
        vals['currency_note'] = self._paseo_currency_note(data)
        if data['shared_targets']:
            vals['shared_target_note'] = self.env._(
                'Some targets are shared with companies that are not selected: the target shows the full '
                'shared amount, achieved counts the selected companies only (%s).',
                ', '.join(name for _cid, name in companies) or self._paseo_selected_companies()[:1].name)
        vals['show_team_summary'] = not self.team_id and not self.employee_id and len(real_teams) > 1
        vals['team_html'] = self._paseo_render_teams(real_teams, currency) if vals['show_team_summary'] else False
        return vals

    # ------------------------------------------------------------------
    # Rendering (server side HTML, no JavaScript)
    # ------------------------------------------------------------------
    def _paseo_money(self, amount, currency):
        return format_amount(self.env, amount, currency)

    @staticmethod
    def _paseo_compact(amount, currency):
        """Short amount for chart labels: 1.2L / 3.4Cr for INR, 1.2K / 3.4M otherwise."""
        sign = '-' if amount < 0 else ''
        value = abs(amount)
        steps = [(1e7, 'Cr'), (1e5, 'L'), (1e3, 'K')] if currency.name == 'INR' \
            else [(1e9, 'B'), (1e6, 'M'), (1e3, 'K')]
        for size, suffix in steps:
            if value >= size:
                number = ('%.1f' % (value / size)).rstrip('0').rstrip('.')
                return '%s%s%s%s' % (sign, currency.symbol or '', number, suffix)
        return '%s%s%.0f' % (sign, currency.symbol or '', value)

    def _paseo_progress(self, rate):
        width = min(max(rate * 100.0, 0.0), 100.0)
        return Markup(
            '<div class="o_paseo_tgt_progress_wrap">'
            '<div class="o_paseo_tgt_progress"><div class="o_paseo_tgt_progress_bar o_paseo_tgt_bar_%s" '
            'style="width: %.1f%%;"></div></div>'
            '<span class="o_paseo_tgt_pct">%.1f%%</span></div>'
        ) % (self._paseo_tone(rate), width, rate * 100.0)

    def _paseo_status_badge(self, status):
        return Markup('<span class="o_paseo_tgt_status %s">%s</span>') % (
            STATUS_CLASSES[status], self._paseo_status_label(status))

    def _paseo_render_achievement_card(self, rate, target):
        tone = self._paseo_tone(rate) if target else 'secondary'
        label = {
            'success': self.env._('Excellent'), 'info': self.env._('Good'),
            'warning': self.env._('Fair'), 'danger': self.env._('Low'),
            'secondary': self.env._('No target'),
        }[tone]
        return Markup(
            '<div class="o_paseo_kpi_card o_paseo_tone_%s o_paseo_static">'
            '<div class="o_paseo_kpi_content">'
            '<div class="o_paseo_kpi_label">%s</div>'
            '<div class="o_paseo_kpi_value">%.1f%%</div>'
            '<div class="o_paseo_kpi_sub">%s</div>'
            '<div class="o_paseo_tgt_card_bar"><span style="width: %.1f%%;"></span></div>'
            '</div>'
            '<span class="o_paseo_kpi_badge"><i class="oi" data-icon="percent"></i></span>'
            '</div>'
        ) % (tone, self.env._('Achievement'), rate * 100.0, label, min(rate * 100.0, 100.0))

    def _paseo_empty(self, message):
        return Markup('<p class="o_paseo_empty_state">%s</p>') % escape(message)

    def _paseo_rank_badge(self, rank):
        extra = {1: ' o_paseo_rank_gold', 2: ' o_paseo_rank_silver', 3: ' o_paseo_rank_bronze'}.get(rank, '')
        return Markup('<span class="o_paseo_rank_badge%s">%s</span>') % (extra, rank)

    def _paseo_render_top_performers(self, rows, currency):
        ranked = [r for r in rows if r['target'] > 0][:5]
        if not ranked:
            return self._paseo_empty(self.env._('No targets for this period.'))
        body = Markup('').join(
            Markup(
                '<div class="o_paseo_tgt_top_row">'
                '%s'
                '<div class="o_paseo_tgt_top_body">'
                '<div class="o_paseo_tgt_top_name" title="%s">%s</div>'
                '<div class="o_paseo_tgt_top_amount"><b>%s</b> %s %s</div>'
                '<div class="o_paseo_tgt_top_bar"><span class="o_paseo_tgt_bar_%s" style="width: %.1f%%;"></span></div>'
                '</div>'
                '<span class="o_paseo_tgt_top_pct o_paseo_tgt_top_pct_%s">%.0f%%</span>'
                '</div>'
            ) % (
                self._paseo_rank_badge(rank), r['name'], r['name'],
                self._paseo_money(r['achieved'], currency), self.env._('of'),
                self._paseo_money(r['target'], currency),
                self._paseo_tone(r['rate']), min(r['rate'] * 100.0, 100.0),
                self._paseo_tone(r['rate']), r['rate'] * 100.0,
            )
            for rank, r in enumerate(ranked, 1))
        return Markup('<div class="o_paseo_tgt_top_list">%s</div>') % body

    def _paseo_render_highlights(self, rows, currency):
        with_target = [r for r in rows if r['target'] > 0]
        if not with_target:
            return False

        def card(tone, icon, label, name, detail):
            return Markup(
                '<div class="col-12 col-md-6 col-xl-3"><div class="o_paseo_tgt_highlight o_paseo_tgt_hl_%s">'
                '<div class="o_paseo_tgt_hl_icon"><i class="oi" data-icon="%s"></i></div>'
                '<div class="o_paseo_tgt_hl_body"><div class="o_paseo_tgt_hl_label">%s</div>'
                '<div class="o_paseo_tgt_hl_name">%s</div><div class="o_paseo_tgt_hl_detail">%s</div></div>'
                '</div></div>'
            ) % (tone, icon, label, name, detail)

        best = with_target[0]
        seller = max(with_target, key=lambda r: r['achieved'])
        cards = [
            card('gold', 'trophy', self.env._('Best Achiever'), best['name'],
                 self.env._('%(rate)s of target · %(amount)s',
                            rate='%.1f%%' % (best['rate'] * 100.0),
                            amount=self._paseo_money(best['achieved'], currency))),
            card('green', 'payments', self.env._('Top Seller'), seller['name'],
                 self.env._('%(amount)s achieved', amount=self._paseo_money(seller['achieved'], currency))),
        ]
        improved = [r for r in with_target if r['prev_achieved'] > 0]
        if improved:
            top = max(improved, key=lambda r: (r['achieved'] - r['prev_achieved']) / r['prev_achieved'])
            change = (top['achieved'] - top['prev_achieved']) / top['prev_achieved'] * 100.0
            cards.append(card('blue', 'show_chart', self.env._('Most Improved'), top['name'],
                              '%s %.1f%% %s' % ('↑' if change >= 0 else '↓', abs(change),
                                                self.env._('vs previous period'))))
        else:
            cards.append(card('blue', 'show_chart', self.env._('Most Improved'), '—',
                              self.env._('No sales in the previous period')))
        low = with_target[-1]
        if len(with_target) > 1 and low['status'] != 'achieved':
            cards.append(card('red', 'warning', self.env._('Needs Attention'), low['name'],
                              self.env._('%(rate)s of target · %(left)s to go',
                                         rate='%.1f%%' % (low['rate'] * 100.0),
                                         left=self._paseo_money(max(low['target'] - low['achieved'], 0.0),
                                                                currency))))
        else:
            reached = sum(1 for r in with_target if r['status'] == 'achieved')
            cards.append(card('red', 'group', self.env._('Team Status'),
                              '%s / %s' % (reached, len(with_target)), self.env._('reached the target')))
        return Markup('<div class="row g-3">%s</div>') % Markup('').join(cards)

    def _paseo_render_summary(self, data):
        """Simple hero card: ring, status, one headline, one sentence, team counts."""
        totals, pace, currency = data['totals'], data['pace'], data['currency']
        money = lambda amount: self._paseo_compact(amount, currency)  # noqa: E731
        target, achieved, rate, status = totals['target'], totals['achieved'], totals['rate'], totals['status']
        tone = self._paseo_tone(rate) if target else 'secondary'
        gap = max(target - achieved, 0.0)
        _ = self.env._

        if status == 'no_target':
            message = _('No target set for this period.')
        elif status == 'upcoming':
            message = _('Starts in %(days)s day(s).', days=(data['date_from'] - data['today']).days)
        elif status == 'achieved':
            message = _('Target reached. Well done!')
        elif status == 'missed':
            message = _('Closed %(gap)s short of target.', gap=money(gap))
        else:
            message = _('%(gap)s to go · %(per_day)s per day · %(days)s day(s) left',
                        gap=money(gap), per_day=money(pace['required_per_day']), days=pace['days_left'])

        counts = Markup(
            '<div class="o_paseo_tgt_counts">'
            '<span class="o_paseo_tgt_count o_paseo_tgt_count_ok"><b>%s</b> %s</span>'
            '<span class="o_paseo_tgt_count o_paseo_tgt_count_track"><b>%s</b> %s</span>'
            '<span class="o_paseo_tgt_count o_paseo_tgt_count_behind"><b>%s</b> %s</span>'
            '</div>'
        ) % (totals['reached'], _('reached'), totals['on_track'], _('on track'), totals['behind'], _('behind'))

        return Markup(
            '<div class="o_paseo_tgt_hero o_paseo_tgt_hero_%s">'
            '<div class="o_paseo_tgt_ring" style="--pct: %.1f;">'
            '<div class="o_paseo_tgt_ring_inner"><span class="o_paseo_tgt_ring_pct">%.0f%%</span></div></div>'
            '<div class="o_paseo_tgt_hero_body">'
            '%s'
            '<div class="o_paseo_tgt_hero_title">%s</div>'
            '<div class="o_paseo_tgt_hero_msg">%s</div>'
            '%s'
            '</div></div>'
        ) % (
            tone, min(rate * 100.0, 100.0), rate * 100.0,
            self._paseo_status_badge(status),
            _('%(achieved)s of %(target)s', achieved=money(achieved), target=money(target)),
            message, counts,
        )

    def _paseo_render_leaderboard(self, rows, currency, is_running=False, prev_label='', filtered=False,
                                  compare=True):
        if not rows:
            if filtered:
                return self._paseo_empty(self.env._('No sales person with this status. Choose "All" to see everyone.'))
            return self._paseo_empty(self.env._('No sales person has a target in this period.'))
        vs_header = self.env._('vs %s', prev_label) if prev_label else self.env._('vs Prev.')
        body = []
        for r in rows:
            balance = r['balance']
            if balance > 0:
                balance_html = Markup('<span class="text-danger">%s</span>') % self._paseo_money(balance, currency)
            else:
                balance_html = Markup('<span class="text-success">+%s</span>') % self._paseo_money(-balance, currency)
            if r['change'] is not None:
                change = r['change'] * 100.0
                trend = Markup('<span class="%s">%s %.0f%%</span>') % (
                    'text-success' if change >= 0 else 'text-danger', '↑' if change >= 0 else '↓', abs(change))
            else:
                trend = Markup('<span class="text-muted">—</span>')
            body.append(Markup(
                '<tr>'
                '<td>%s</td>'
                '<td><div class="o_paseo_salesperson_name">%s</div><div class="o_paseo_tgt_team">%s</div></td>'
                '<td class="text-end">%s</td>'
                '<td class="text-end o_paseo_sales_amount">%s</td>'
                '<td class="text-end">%s</td>'
                '<td class="o_paseo_tgt_progress_cell">%s</td>'
                '%s'
                '<td class="text-center">%s</td>'
                '</tr>'
            ) % (
                self._paseo_rank_badge(r['rank']), r['name'], r['teams'] or '',
                self._paseo_money(r['target'], currency), self._paseo_money(r['achieved'], currency),
                balance_html, self._paseo_progress(r['rate']),
                Markup('<td class="text-end">%s</td>') % trend if compare else Markup(''),
                self._paseo_status_badge(r['status']),
            ))
        total_target = sum(r['target'] for r in rows)
        total_achieved = sum(r['achieved'] for r in rows)
        total_prev = sum(r['prev_achieved'] for r in rows)
        total_rate = total_achieved / total_target if total_target else 0.0
        if total_prev:
            change = (total_achieved - total_prev) / abs(total_prev) * 100.0
            total_trend = '%s %.0f%%' % ('↑' if change >= 0 else '↓', abs(change))
        else:
            total_trend = '—'
        footer = Markup(
            '<tr class="o_paseo_tgt_total">'
            '<td></td><td>%s</td><td class="text-end">%s</td><td class="text-end">%s</td>'
            '<td class="text-end">%s</td><td class="o_paseo_tgt_progress_cell">%s</td>'
            '%s<td></td></tr>'
        ) % (
            self.env._('Total (%s shown)', len(rows)) if filtered else self.env._('Total'),
            self._paseo_money(total_target, currency),
            self._paseo_money(total_achieved, currency),
            self._paseo_money(total_target - total_achieved, currency),
            self._paseo_progress(total_rate),
            Markup('<td class="text-end">%s</td>') % total_trend if compare else Markup(''),
        )
        labels = [self.env._('Rank'), self.env._('Sales Person'), self.env._('Target'), self.env._('Achieved'),
                  self.env._('Balance'), self.env._('Progress')]
        labels += ([vs_header] if compare else []) + [self.env._('Status')]
        aligns = ['', '', 'text-end', 'text-end', 'text-end', ''] + (['text-end'] if compare else []) + ['text-center']
        header = Markup('<thead><tr>%s</tr></thead>') % Markup('').join(
            Markup('<th class="%s">%s</th>') % (align, label) for align, label in zip(aligns, labels))
        return Markup(
            '<div class="table-responsive"><table class="table table-sm table-hover o_paseo_tgt_table">'
            '%s<tbody>%s</tbody><tfoot>%s</tfoot></table></div>'
        ) % (header, Markup('').join(body), footer)

    def _paseo_render_company_split(self, data, rows):
        """Company-wise attainment for the sales person chosen at the top (all when none):
        one line per company, amounts in the target currency, one total per currency."""
        _ = self.env._
        lines, totals = company_lines(data, rows)
        person = self.employee_id.sudo()
        if not lines:
            return self._paseo_empty(_('No target for %s in this period.', person.name) if person
                                     else _('No sales person in this status.'))
        single = bool(person) or len({line['emp_id'] for line in lines}) == 1
        money = self._paseo_money

        def row(first, second, target, achieved, rate, currency, css=''):
            return Markup(
                '<tr%s><td class="o_paseo_salesperson_name">%s</td>%s<td class="text-end">%s</td>'
                '<td class="text-end o_paseo_sales_amount">%s</td><td class="o_paseo_tgt_progress_cell">%s</td></tr>'
            ) % (Markup(' class="%s"') % css if css else '', first,
                 '' if single else Markup('<td>%s</td>') % second,
                 money(target, currency), money(achieved, currency), self._paseo_progress(rate))

        body = Markup('').join(row(line['company'], line['name'], line['target'], line['achieved'],
                                   line['rate'], line['currency']) for line in lines)
        footer = Markup('').join(row(
            _('Total') if len(totals) == 1 else _('Total %s', total['currency'].name), '',
            total['target'], total['achieved'], total['rate'], total['currency'], 'o_paseo_summary_total')
            for total in totals)
        labels = [(_('Company'), '')] + ([] if single else [(_('Sales Person'), '')]) + [
            (_('Target'), 'text-end'), (_('Achieved'), 'text-end'), (_('% of Target'), '')]
        header = Markup('').join(Markup('<th class="%s">%s</th>') % (css, label) for label, css in labels)
        return Markup(
            '<div class="table-responsive"><table class="table table-sm table-hover o_paseo_summary_table">'
            '<thead><tr>%s</tr></thead><tbody>%s</tbody><tfoot>%s</tfoot></table></div>'
        ) % (header, body, footer)

    def _paseo_currency_note(self, data):
        """Warning when the targets or the selected companies use more than one currency."""
        currency = data['currency']
        used = data.get('target_currencies') or currency
        used |= self._paseo_selected_companies().currency_id
        if len(used) < 2:
            return False
        return self.env._(
            'Different currencies (%(currencies)s): totals, leaderboard and charts are converted to %(main)s. '
            'Company-wise Attainment shows each target in its own currency. '
            'Change "Show Amounts In" under Comparison & options to use another currency.',
            currencies=', '.join(sorted(used.mapped('name'))), main=currency.name)

    def _paseo_render_trend(self, months, targets, achieved, currency):
        if not any(targets) and not any(achieved):
            return self._paseo_empty(self.env._('No targets in this year.'))
        top = max(max(targets), max(achieved), 1.0)
        today = fields.Date.context_today(self)
        cols = []
        for (m_from, m_to), tgt, ach in zip(months, targets, achieved):
            rate = ach / tgt if tgt else 0.0
            selected = m_from <= self.date_to and m_to >= self.date_from
            classes = 'o_paseo_tgt_col'
            if selected:
                classes += ' o_paseo_tgt_col_selected'
            if m_from > today:
                classes += ' o_paseo_tgt_col_future'
            title = '%s · %s: %s · %s: %s · %.1f%%' % (
                format_date(self.env, m_from, date_format='MMMM y'),
                self.env._('Target'), self._paseo_money(tgt, currency),
                self.env._('Achieved'), self._paseo_money(ach, currency), rate * 100.0)
            cols.append(Markup(
                '<div class="%s" title="%s">'
                '<div class="o_paseo_tgt_col_value">%s</div>'
                '<div class="o_paseo_tgt_bars">'
                '<div class="o_paseo_tgt_bar o_paseo_tgt_bar_target" style="height: %.1f%%;"></div>'
                '<div class="o_paseo_tgt_bar o_paseo_tgt_bar_%s" style="height: %.1f%%;"></div>'
                '</div>'
                '<div class="o_paseo_tgt_col_label">%s</div>'
                '<div class="o_paseo_tgt_col_pct">%s</div>'
                '</div>'
            ) % (
                classes, title,
                self._paseo_compact(ach, currency) if ach else '',
                tgt / top * 100.0,
                self._paseo_tone(rate) if tgt and m_from <= today else 'muted', max(ach, 0.0) / top * 100.0,
                format_date(self.env, m_from, date_format='MMM'),
                ('%.0f%%' % (rate * 100.0)) if tgt and m_from <= today else '—',
            ))
        legend = Markup(
            '<div class="o_paseo_tgt_legend">'
            '<span><i class="o_paseo_tgt_swatch o_paseo_tgt_swatch_target"></i>%s</span>'
            '<span><i class="o_paseo_tgt_swatch o_paseo_tgt_swatch_achieved"></i>%s</span>'
            '<span class="o_paseo_tgt_legend_total">%s: %s · %s: %s</span>'
            '</div>'
        ) % (
            self.env._('Target'), self.env._('Achieved'),
            self.env._('Year target'), self._paseo_money(sum(targets), currency),
            self.env._('Year achieved'), self._paseo_money(sum(achieved), currency),
        )
        return Markup('<div class="o_paseo_tgt_chart">%s<div class="o_paseo_tgt_cols">%s</div></div>') % (
            legend, Markup('').join(cols))

    def _paseo_render_teams(self, teams, currency):
        rows = []
        items = sorted(teams.items(), key=lambda kv: -(kv[1]['achieved'] / kv[1]['target'] if kv[1]['target'] else 0))
        for name, data in items:
            rate = data['achieved'] / data['target'] if data['target'] else 0.0
            rows.append(Markup(
                '<tr><td class="o_paseo_salesperson_name">%s</td><td class="text-end">%s</td>'
                '<td class="text-end">%s</td><td class="text-end o_paseo_sales_amount">%s</td>'
                '<td class="o_paseo_tgt_progress_cell">%s</td></tr>'
            ) % (
                name or self.env._('No Team'), len(data['employees']),
                self._paseo_money(data['target'], currency), self._paseo_money(data['achieved'], currency),
                self._paseo_progress(rate),
            ))
        header = Markup(
            '<thead><tr><th>%s</th><th class="text-end">%s</th><th class="text-end">%s</th>'
            '<th class="text-end">%s</th><th>%s</th></tr></thead>'
        ) % (self.env._('Sales Team'), self.env._('Sales Persons'), self.env._('Target'),
             self.env._('Achieved'), self.env._('Progress'))
        return Markup(
            '<div class="table-responsive"><table class="table table-sm table-hover o_paseo_tgt_table">'
            '%s<tbody>%s</tbody></table></div>'
        ) % (header, Markup('').join(rows))

    # ------------------------------------------------------------------
    # Drill-down
    # ------------------------------------------------------------------
    def _paseo_range_lines(self):
        return self.env['sale.employee.target.line'].search(
            self._paseo_line_domain(self.date_from, self.date_to))

    def action_view_target_lines(self):
        self.ensure_one()
        lines = self._paseo_range_lines()
        lines.sudo()._refresh_achievement()
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._('Targets: %s', self.range_label),
            'res_model': 'sale.employee.target.line',
            'view_mode': 'list,pivot,graph',
            'views': [(self.env.ref('paseo_ms_target.sale_employee_target_line_view_list').id, 'list'),
                      (self.env.ref('paseo_ms_target.sale_employee_target_line_view_pivot').id, 'pivot'),
                      (self.env.ref('paseo_ms_target.sale_employee_target_line_view_graph').id, 'graph')],
            'search_view_id': [self.env.ref('paseo_ms_target.sale_employee_target_line_view_search').id],
            'domain': [('id', 'in', lines.ids)],
            'context': {'create': False},
            'target': 'current',
        }

    def action_view_documents(self):
        """Sales orders / invoices of the sales persons with a target in the period."""
        self.ensure_one()
        Line = self.env['sale.employee.target.line']
        domains = []
        selected = self._paseo_selected_companies()
        lines = self._paseo_range_lines().sudo()
        # group by the target's companies that are selected (a shared target counts there only)
        for company_ids, group in lines.grouped(lambda l: tuple(sorted(set(l.company_ids.ids) & set(selected.ids)))).items():
            if not company_ids:
                continue
            companies = self.env['res.company'].browse(company_ids)
            for tz, emps in group.employee_id.sudo().grouped(lambda e: e.tz or 'UTC').items():
                _model, _field, domain = Line._get_source_domain(
                    companies, self.basis, self.date_from, self.date_to, emps, tz)
                if domain is not None:
                    domains.append(domain)
        domain = list(Domain.OR(domains)) if domains else [('id', '=', 0)]
        if self.basis == 'order':
            model, views = 'sale.order', [(self.env.ref('sale.view_order_tree').id, 'list'), (False, 'form')]
            name = self.env._('Sales Orders: %s', self.range_label)
        else:
            model = 'account.move'
            views = [(self.env.ref('account.view_out_invoice_tree').id, 'list'), (False, 'form')]
            name = self.env._('Invoices: %s', self.range_label)
        return {
            'type': 'ir.actions.act_window',
            'name': name,
            'res_model': model,
            'view_mode': 'list,form',
            'views': views,
            'domain': domain,
            'context': {'create': False},
            'target': 'current',
        }

    def action_open_targets(self):
        return self.env['ir.actions.actions']._for_xml_id('paseo_ms_target.sale_employee_target_action')

    # ------------------------------------------------------------------
    # Downloads (Excel / PDF of exactly what the dashboard shows)
    # ------------------------------------------------------------------
    def _paseo_filter_values(self):
        """Current filters, as values for ``new()`` / the report wizard."""
        self.ensure_one()
        return {
            'period_type': self.period_type,
            'year': self.year,
            'month': self.month,
            'quarter': self.quarter,
            'basis': self.basis,
            'employee_id': self.employee_id.id,
            'team_id': self.team_id.id,
            'include_draft': self.include_draft,
            'compare_to': self.compare_to,
            'status_filter': self.status_filter,
            'display_currency_id': self.display_currency_id.id,
            'company_ids': [Command.set(self._paseo_selected_companies().ids)],
        }

    def _paseo_report_wizard(self):
        self.ensure_one()
        return self.env['paseo.target.report.wizard'].create(self._paseo_filter_values())

    def action_download_xlsx(self):
        return self._paseo_report_wizard().action_download_xlsx()

    def action_download_pdf(self):
        return self._paseo_report_wizard().action_download_pdf()

    def action_open_report_wizard(self):
        """Report dialog pre-filled with the dashboard filters (choose sections / format)."""
        self.ensure_one()
        wizard = self._paseo_report_wizard()
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._('Download Target Report'),
            'res_model': wizard._name,
            'res_id': wizard.id,
            'view_mode': 'form',
            'views': [(False, 'form')],
            'target': 'new',
        }

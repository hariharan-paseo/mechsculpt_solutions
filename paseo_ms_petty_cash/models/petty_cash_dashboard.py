# -*- coding: utf-8 -*-
"""Petty cash dashboard – plain XML views + SCSS, no custom JavaScript.

* One record per user: it only remembers the user's filters. The company is NOT
  stored on the record – it always follows the company currently selected in the
  company switcher (``self.env.company``), so switching company reloads the same
  dashboard with the figures of the newly selected company.
* Every figure is computed in ONE pass (``_compute_dashboard``) with grouped SQL
  queries on standard objects (account.journal holders, account.move.line cash
  movements, hr.expense, vendor bills) – about 15 queries whatever the volume.
* Petty cash lives inside one company and in that company's currency: the
  dashboard shows the active company in its own currency, plus (for managers
  with several companies selected) one overview line per company in that
  company's currency – amounts of different currencies are never added up.
"""
from collections import defaultdict
from datetime import date as Date

from dateutil.relativedelta import relativedelta
from markupsafe import Markup, escape

from odoo import api, fields, models
from odoo.tools import date_utils

from .account_journal import MANAGER_GROUP, PETTY_CASH_OPERATIONS

PERIODS = [
    ('today', 'Today'),
    ('week', 'This Week'),
    ('month', 'This Month'),
    ('last_month', 'Last Month'),
    ('quarter', 'This Quarter'),
    ('year', 'This Year'),
    ('all', 'All Time'),
    ('custom', 'Custom'),
]
SPENT_STATES = ('approved', 'posted', 'in_payment', 'paid')
OP_ICONS = {'issue': 'south', 'purchase': 'shopping_cart', 'expense': 'receipt_long',
            'return': 'undo', 'transfer': 'sync_alt', 'other': 'tune'}
DASH_FIELDS = [
    'kpi_cash_in_hand', 'kpi_available', 'kpi_total_limit', 'kpi_issued', 'kpi_bills', 'kpi_expense',
    'kpi_owner_issued', 'kpi_owner_count',
    'kpi_spent', 'kpi_returned', 'kpi_transfer', 'kpi_other', 'kpi_opening', 'kpi_closing', 'kpi_pending',
    'kpi_pending_count', 'kpi_holder_count', 'kpi_low_count', 'kpi_negative_count', 'kpi_alert_count',
    'kpi_txn_count', 'kpi_transfer_count', 'kpi_bill_todo_count', 'kpi_bill_todo_amount', 'kpi_utilization', 'journal_ids',
    'pending_expense_ids', 'my_journal_id', 'html_flow', 'html_holders', 'html_categories', 'html_trend',
    'html_vendors', 'html_recent', 'html_companies', 'show_companies',
]


class PettyCashDashboard(models.Model):
    _name = 'paseo.petty.cash.dashboard'
    _description = 'Petty Cash Dashboard'
    _rec_name = 'display_title'

    user_id = fields.Many2one('res.users', required=True, default=lambda self: self.env.user,
                              index=True, ondelete='cascade')
    # Always the ACTIVE company of the company switcher (not stored): switching company
    # refreshes the whole dashboard for the newly selected company.
    company_id = fields.Many2one('res.company', compute='_compute_company', string="Company")
    currency_id = fields.Many2one('res.currency', compute='_compute_company')
    display_title = fields.Char(compute='_compute_role')
    is_manager = fields.Boolean(compute='_compute_role')

    # ---- filters (remembered per user; ignored when they belong to another company) ----
    period = fields.Selection(PERIODS, default='month', required=True)
    custom_date_from = fields.Date(string="From")
    custom_date_to = fields.Date(string="To")
    date_from = fields.Date(compute='_compute_dates')
    date_to = fields.Date(compute='_compute_dates')
    period_label = fields.Char(compute='_compute_dates')
    department_id = fields.Many2one('hr.department', string="Department",
                                    domain="[('company_id', 'in', (False, company_id))]")
    journal_filter_ids = fields.Many2many(
        'account.journal', string="Holders",
        domain="[('is_petty_cash', '=', True), ('company_id', '=', company_id)]",
        help="Leave empty to include every cash holder of the company.")

    # ---- figures (one compute) ---------------------------------------------
    kpi_cash_in_hand = fields.Monetary(compute='_compute_dashboard', string="Cash In Hand")
    kpi_available = fields.Monetary(compute='_compute_dashboard', string="Available")
    kpi_total_limit = fields.Monetary(compute='_compute_dashboard', string="Total Limits")
    kpi_issued = fields.Monetary(compute='_compute_dashboard', string="Funds Sent")
    kpi_owner_issued = fields.Monetary(compute='_compute_dashboard', string="Owner Account")
    kpi_owner_count = fields.Integer(compute='_compute_dashboard')
    kpi_bills = fields.Monetary(compute='_compute_dashboard', string="Purchase Bills Paid")
    kpi_bill_todo_amount = fields.Monetary(compute='_compute_dashboard', string="Purchase Bills to Pay")
    kpi_expense = fields.Monetary(compute='_compute_dashboard', string="Expenses Paid")
    kpi_spent = fields.Monetary(compute='_compute_dashboard', string="Total Spent")
    kpi_returned = fields.Monetary(compute='_compute_dashboard', string="Returned")
    kpi_transfer = fields.Monetary(compute='_compute_dashboard', string="Holder Transfers (net)")
    kpi_other = fields.Monetary(compute='_compute_dashboard', string="Adjustments")
    kpi_opening = fields.Monetary(compute='_compute_dashboard', string="Opening Balance")
    kpi_closing = fields.Monetary(compute='_compute_dashboard', string="Closing Balance")
    kpi_pending = fields.Monetary(compute='_compute_dashboard', string="Pending Approval")
    kpi_pending_count = fields.Integer(compute='_compute_dashboard')
    kpi_holder_count = fields.Integer(compute='_compute_dashboard')
    kpi_low_count = fields.Integer(compute='_compute_dashboard')
    kpi_negative_count = fields.Integer(compute='_compute_dashboard')
    kpi_alert_count = fields.Integer(compute='_compute_dashboard')
    kpi_txn_count = fields.Integer(compute='_compute_dashboard')
    kpi_transfer_count = fields.Integer(compute='_compute_dashboard')
    kpi_bill_todo_count = fields.Integer(compute='_compute_dashboard')
    kpi_utilization = fields.Float(compute='_compute_dashboard', string="Utilization")
    journal_ids = fields.Many2many('account.journal', compute='_compute_dashboard', string="Cash Holders")
    my_journal_id = fields.Many2one('account.journal', compute='_compute_dashboard', string="My Petty Cash")
    pending_expense_ids = fields.Many2many('hr.expense', compute='_compute_dashboard', string="Waiting Approval")
    show_companies = fields.Boolean(compute='_compute_dashboard')

    html_flow = fields.Html(compute='_compute_dashboard', sanitize=False)
    html_holders = fields.Html(compute='_compute_dashboard', sanitize=False)
    html_categories = fields.Html(compute='_compute_dashboard', sanitize=False)
    html_trend = fields.Html(compute='_compute_dashboard', sanitize=False)
    html_vendors = fields.Html(compute='_compute_dashboard', sanitize=False)
    html_recent = fields.Html(compute='_compute_dashboard', sanitize=False)
    html_companies = fields.Html(compute='_compute_dashboard', sanitize=False)

    # ------------------------------------------------------------------
    @api.model
    def action_open_dashboard(self):
        dashboard = self.search([('user_id', '=', self.env.uid)], limit=1, order='id')
        if not dashboard:
            dashboard = self.create({'user_id': self.env.uid})
        dashboard._clear_foreign_filters()
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._("Petty Cash Dashboard"),
            'res_model': self._name,
            'res_id': dashboard.id,
            'view_mode': 'form',
            'views': [(self.env.ref('paseo_ms_petty_cash.view_petty_cash_dashboard_form').id, 'form')],
            'target': 'current',
            'context': {'form_view_initial_mode': 'edit'},
        }

    def action_refresh(self):
        self._clear_foreign_filters()
        return True

    @api.depends_context('company', 'allowed_company_ids')
    def _compute_company(self):
        company = self.env.company
        for rec in self:
            rec.company_id = company
            rec.currency_id = company.currency_id

    def _clear_foreign_filters(self):
        """Drop remembered filters that belong to another company than the active one."""
        company = self.env.company
        for rec in self:
            vals = {}
            if rec.department_id and rec.department_id.company_id not in (company, self.env['res.company']):
                vals['department_id'] = False
            foreign = rec.journal_filter_ids.filtered(lambda j: j.company_id != company)
            if foreign:
                vals['journal_filter_ids'] = [(3, j.id) for j in foreign]
            if vals:
                rec.write(vals)

    def action_reset_filters(self):
        self.write({'period': 'month', 'custom_date_from': False, 'custom_date_to': False,
                    'department_id': False, 'journal_filter_ids': [(5, 0, 0)]})
        return True

    @api.depends_context('uid', 'company')
    @api.depends('user_id')
    def _compute_role(self):
        is_manager = self.env.user.has_group(MANAGER_GROUP)
        for rec in self:
            rec.display_title = self.env._("Petty Cash Dashboard")
            rec.is_manager = is_manager

    @api.depends('period', 'custom_date_from', 'custom_date_to')
    def _compute_dates(self):
        today = fields.Date.context_today(self)
        for rec in self:
            dfrom, dto = rec._get_period_dates(today)
            rec.date_from, rec.date_to = dfrom, dto
            if rec.period == 'all':
                rec.period_label = self.env._("All time")
            elif dfrom == dto:
                rec.period_label = rec._fmt_date(dfrom)
            else:
                rec.period_label = '%s → %s' % (rec._fmt_date(dfrom), rec._fmt_date(dto))

    def _fmt_date(self, d):
        lang = self.env['res.lang']._get_data(code=self.env.lang or 'en_US')
        return d.strftime(lang.date_format) if lang and lang.date_format else fields.Date.to_string(d)

    def _get_period_dates(self, today):
        self.ensure_one()
        p = self.period
        if p == 'today':
            return today, today
        if p in ('week', 'month', 'quarter', 'year'):
            return date_utils.start_of(today, p), date_utils.end_of(today, p)
        if p == 'last_month':
            d = today - relativedelta(months=1)
            return date_utils.start_of(d, 'month'), date_utils.end_of(d, 'month')
        if p == 'custom':
            return self.custom_date_from or Date(today.year, 1, 1), self.custom_date_to or today
        return False, False

    # ------------------------------------------------------------------
    # Scope (standard objects, current company only)
    # ------------------------------------------------------------------
    def _holder_domain(self, active_only=True):
        self.ensure_one()
        domain = [('is_petty_cash', '=', True), ('company_id', '=', self.company_id.id)]
        if not self.is_manager:
            domain.append(('petty_cash_user_id', '=', self.env.uid))
        if self.department_id and self.department_id.company_id in (self.company_id, self.env['res.company']):
            domain.append(('petty_cash_department_id', '=', self.department_id.id))
        journal_filter = self.journal_filter_ids.filtered(lambda j: j.company_id == self.company_id)
        if journal_filter:
            domain.append(('id', 'in', journal_filter.ids))
        return domain

    def _holders(self, active_only=True):
        Journal = self.env['account.journal'].sudo()
        if not active_only:
            Journal = Journal.with_context(active_test=False)
        return Journal.search(self._holder_domain(), order='name')

    def _period_domain(self, field='date'):
        return [(field, '>=', self.date_from), (field, '<=', self.date_to)] if self.date_from else []

    def _line_domain(self, accounts, with_period=True):
        domain = [('account_id', 'in', accounts.ids), ('parent_state', '=', 'posted'),
                  ('company_id', '=', self.company_id.id)]
        return domain + (self._period_domain() if with_period else [])

    # ------------------------------------------------------------------
    # Single compute
    # ------------------------------------------------------------------
    @api.depends('period', 'custom_date_from', 'custom_date_to', 'department_id', 'journal_filter_ids',
                 'company_id', 'date_from', 'date_to', 'is_manager')
    @api.depends_context('uid', 'company', 'allowed_company_ids')
    def _compute_dashboard(self):
        for rec in self:
            rec.update(rec._dashboard_values())

    def _op_sums(self, domain):
        res = defaultdict(float)
        for operation, balance in self.env['account.move.line'].sudo()._read_group(
                domain, ['move_id.petty_cash_operation'], ['balance:sum']):
            res[operation or 'other'] += balance or 0.0
        return res

    def _owner_journals(self):
        return self.env['account.journal']._petty_cash_owner_journals(self.company_id)

    def _owner_issued(self, accounts):
        """Funds sent to the holders out of the Company Owner Account journals."""
        groups = self.env['account.move.line'].sudo()._read_group(
            self._line_domain(accounts) + [
                ('move_id.petty_cash_operation', '=', 'issue'),
                ('move_id.petty_cash_source_journal_id.is_petty_cash_owner', '=', True),
            ], [], ['balance:sum'])
        return groups[0][0] or 0.0 if groups else 0.0

    def _dashboard_values(self):
        self.ensure_one()
        cur = self.currency_id
        Line = self.env['account.move.line'].sudo()
        Expense = self.env['hr.expense'].sudo()
        Move = self.env['account.move'].sudo()

        holders = self._holders()
        all_holders = self._holders(active_only=False)
        accounts = all_holders.default_account_id
        holders_sorted = holders.sorted(lambda j: -j.petty_cash_balance)
        cash = sum(all_holders.mapped('petty_cash_balance'))

        pending = Expense.search([('petty_cash_journal_id', 'in', all_holders.ids), ('state', '=', 'submitted')],
                                 order='date asc, id asc')
        pending_amount = sum(pending.mapped('total_amount'))

        sums = self._op_sums(self._line_domain(accounts))
        opening = sum(self._op_sums(self._line_domain(accounts, False) + [('date', '<', self.date_from)]).values()) \
            if self.date_from else 0.0
        issued, returned = sums['issue'], -sums['return']
        bills, expense = -sums['purchase'], -sums['expense']
        spent = bills + expense
        low = holders.filtered(lambda j: j.petty_cash_status in ('low', 'empty'))
        negative = all_holders.filtered(lambda j: j.petty_cash_status == 'negative')
        base = opening + issued + sums['transfer']
        period_moves = [('journal_id', 'in', all_holders.ids), ('state', '=', 'posted')] + self._period_domain()
        my_journal = holders.filtered(lambda j: j.petty_cash_user_id == self.env.user)[:1]
        bill_todo_count, bill_todo_amount = 0, 0.0
        if self.is_manager:
            for amount, count in Move._read_group(self._bills_to_pay_domain(), [],
                                                  ['amount_residual_signed:sum', '__count']):
                bill_todo_count, bill_todo_amount = count, -(amount or 0.0)

        vals = {
            'kpi_cash_in_hand': cash,
            'kpi_pending': pending_amount,
            'kpi_pending_count': len(pending),
            'kpi_available': cash - pending_amount,
            'kpi_total_limit': sum(holders.mapped('petty_cash_limit')),
            'kpi_issued': issued,
            'kpi_owner_issued': self._owner_issued(accounts),
            'kpi_owner_count': len(self._owner_journals()),
            'kpi_bills': bills,
            'kpi_expense': expense,
            'kpi_spent': spent,
            'kpi_returned': returned,
            'kpi_transfer': sums['transfer'],
            'kpi_other': sums['other'],
            'kpi_opening': opening,
            'kpi_closing': opening + sum(sums.values()),
            'kpi_holder_count': len(holders),
            'kpi_low_count': len(low),
            'kpi_negative_count': len(negative),
            'kpi_alert_count': len(low | negative),
            'kpi_txn_count': Line.search_count(self._line_domain(accounts)),
            'kpi_transfer_count': Move.search_count(period_moves + [('petty_cash_operation', '=', 'transfer')]),
            'kpi_bill_todo_count': bill_todo_count,
            'kpi_bill_todo_amount': bill_todo_amount,
            'kpi_utilization': (spent / base * 100.0) if base > 0 else 0.0,
            'journal_ids': [(6, 0, holders_sorted.ids)],
            'my_journal_id': my_journal.id,
            'pending_expense_ids': [(6, 0, pending.ids)],
        }
        vals['html_flow'] = self._render_flow(vals)
        vals['html_holders'] = self._render_holders(holders_sorted)
        vals['html_categories'] = self._render_categories(all_holders)
        vals['html_vendors'] = self._render_vendors(accounts)
        vals['html_trend'] = self._render_trend(accounts)
        vals['html_recent'] = self._render_recent(accounts)
        vals['html_companies'], vals['show_companies'] = self._render_companies()
        return vals

    # ------------------------------------------------------------------
    # HTML blocks (pure markup + SCSS classes)
    # ------------------------------------------------------------------
    def _money(self, amount, currency=None):
        return escape((currency or self.currency_id).format(amount or 0.0))

    def _empty(self, text, icon='inbox'):
        return Markup('<div class="o_pcd_empty"><i class="oi" data-icon="%s"></i><span>%s</span></div>') % (icon, text)

    def _render_flow(self, v):
        steps = [
            ('base', self.env._("Opening"), v['kpi_opening']),
            ('in', self.env._("Funds sent"), v['kpi_issued']),
        ]
        if not self.currency_id.is_zero(v['kpi_transfer']):
            steps.append(('transfer', self.env._("Holder transfers"), v['kpi_transfer']))
        steps += [
            ('out', self.env._("Expenses"), -v['kpi_expense']),
            ('bill', self.env._("Purchase bills"), -v['kpi_bills']),
            ('return', self.env._("Returned"), -v['kpi_returned']),
        ]
        if not self.currency_id.is_zero(v['kpi_other']):
            steps.append(('neutral', self.env._("Adjustments"), v['kpi_other']))
        steps.append(('total', self.env._("Closing"), v['kpi_closing']))
        parts = []
        for kind, label, amount in steps:
            sign = '' if kind in ('base', 'total') else ('+ ' if amount >= 0 else '− ')
            parts.append(Markup(
                '<div class="o_pcd_flow_step o_pcd_flow_%s"><span>%s</span><b>%s%s</b></div>') % (
                kind, label, sign, self._money(abs(amount) if sign else amount)))
        return Markup('<div class="o_pcd_flow">%s</div>') % Markup('').join(parts)

    def _render_holders(self, holders):
        holders = holders[:10]
        if not holders:
            return self._empty(self.env._("No cash holder yet."), 'person_add')
        top = max([abs(j.petty_cash_balance) for j in holders] + [j.petty_cash_limit for j in holders] + [1.0])
        rows = []
        for j in holders:
            pct = max(0.0, min(100.0, abs(j.petty_cash_balance) / top * 100.0))
            lim = Markup('<i class="o_pcd_bar_limit" style="left:%.1f%%" title="%s"></i>') % (
                min(100.0, j.petty_cash_limit / top * 100.0), self.env._("Limit")) if j.petty_cash_limit else Markup('')
            name = j.petty_cash_employee_id.name or j.name
            rows.append(Markup(
                '<div class="o_pcd_bar"><span class="o_pcd_bar_label" title="%s">%s</span>'
                '<span class="o_pcd_bar_track"><i class="o_pcd_bar_fill o_pcd_st_%s" style="width:%.1f%%"></i>%s</span>'
                '<span class="o_pcd_bar_value">%s</span></div>') % (
                name, name, j.petty_cash_status or 'healthy', pct, lim, self._money(j.petty_cash_balance)))
        legend = Markup(
            '<div class="o_pcd_legend"><span><i class="o_pcd_st_healthy"></i>%s</span>'
            '<span><i class="o_pcd_st_low"></i>%s</span><span><i class="o_pcd_st_negative"></i>%s</span>'
            '<span><i class="o_pcd_limit_key"></i>%s</span></div>') % (
            self.env._("Healthy"), self.env._("Low / empty"), self.env._("Overspent"), self.env._("Limit"))
        return Markup('%s%s') % (Markup('').join(rows), legend)

    def _render_categories(self, holders):
        totals = defaultdict(float)
        for product, amount in self.env['hr.expense'].sudo()._read_group(
                [('petty_cash_journal_id', 'in', holders.ids), ('state', 'in', SPENT_STATES)]
                + self._period_domain(), ['product_id'], ['total_amount:sum']):
            totals[product.display_name if product else self.env._("Other expenses")] += amount or 0.0
        for product, account, amount in self.env['account.move.line'].sudo()._read_group(
                [('move_id.petty_cash_journal_ids', 'in', holders.ids), ('parent_state', '=', 'posted'),
                 ('move_id.move_type', 'in', ('in_invoice', 'in_refund')), ('display_type', '=', 'product')]
                + self._period_domain(), ['product_id', 'account_id'], ['balance:sum']):
            totals[product.display_name if product else account.name] += amount or 0.0
        groups = sorted(((k, v) for k, v in totals.items() if v > 0), key=lambda g: -g[1])
        total = sum(v for _k, v in groups)
        if not total:
            return self._empty(self.env._("No spending in this period."), 'donut_small')
        rows = Markup('').join(Markup(
            '<div class="o_pcd_bar"><span class="o_pcd_bar_label" title="%s">%s</span>'
            '<span class="o_pcd_bar_track"><i class="o_pcd_bar_fill o_pcd_c%s" style="width:%.1f%%"></i></span>'
            '<span class="o_pcd_bar_value">%s <small>%.0f%%</small></span></div>') % (
            label, label, idx % 8, amount / total * 100.0, self._money(amount), amount / total * 100.0)
            for idx, (label, amount) in enumerate(groups[:8]))
        return rows

    def _render_vendors(self, accounts):
        groups = self.env['account.move.line'].sudo()._read_group(
            self._line_domain(accounts) + [('move_id.petty_cash_operation', 'in', ('purchase', 'expense')),
                                           ('partner_id', '!=', False)],
            ['partner_id'], ['balance:sum', '__count'])
        groups = sorted([(p, -(b or 0.0), c) for p, b, c in groups if (b or 0.0) < 0], key=lambda g: -g[1])[:6]
        if not groups:
            return self._empty(self.env._("No vendor paid in this period."), 'storefront')
        rows = Markup('').join(
            Markup('<tr><td><i class="oi" data-icon="storefront"></i> %s</td><td class="text-center">%s</td>'
                   '<td class="text-end"><b>%s</b></td></tr>') % (p.display_name, count, self._money(amount))
            for p, amount, count in groups)
        return Markup('<table class="o_pcd_table"><thead><tr><th>%s</th><th class="text-center">%s</th>'
                      '<th class="text-end">%s</th></tr></thead><tbody>%s</tbody></table>') % (
            self.env._("Vendor"), self.env._("Payments"), self.env._("Paid"), rows)

    def _render_trend(self, accounts):
        today = fields.Date.context_today(self)
        start = date_utils.start_of(today - relativedelta(months=5), 'month')
        months = [start + relativedelta(months=i) for i in range(6)]
        data = {m: [0.0, 0.0] for m in months}
        for month, operation, balance in self.env['account.move.line'].sudo()._read_group(
                self._line_domain(accounts, False) + [('date', '>=', start), ('date', '<=', today)],
                ['date:month', 'move_id.petty_cash_operation'], ['balance:sum']):
            key = date_utils.start_of(month, 'month')
            if key not in data:
                continue
            if operation == 'issue':
                data[key][0] += balance or 0.0
            elif operation in ('expense', 'purchase'):
                data[key][1] -= balance or 0.0
        top = max([max(v) for v in data.values()] + [1.0])
        cols = Markup('').join(Markup(
            '<div class="o_pcd_col"><div class="o_pcd_col_bars">'
            '<i class="o_pcd_in" style="height:%.1f%%" title="%s"></i>'
            '<i class="o_pcd_out" style="height:%.1f%%" title="%s"></i>'
            '</div><span>%s</span></div>') % (
            max(i, 0.0) / top * 100.0, self._money(i), max(o, 0.0) / top * 100.0, self._money(o), m.strftime('%b'))
            for m, (i, o) in data.items())
        legend = Markup('<div class="o_pcd_legend"><span><i class="o_pcd_in"></i>%s</span>'
                        '<span><i class="o_pcd_out"></i>%s</span></div>') % (
            self.env._("Funds sent"), self.env._("Spent"))
        return Markup('<div class="o_pcd_cols">%s</div>%s') % (cols, legend)

    def _render_recent(self, accounts):
        lines = self.env['account.move.line'].sudo().search(
            self._line_domain(accounts, False), limit=8, order='date desc, id desc')
        if not lines:
            return self._empty(self.env._("No transaction yet."), 'receipt')
        labels = dict(PETTY_CASH_OPERATIONS)
        rows = []
        for ln in lines:
            op = ln.move_id.petty_cash_operation or 'other'
            source = ln.move_id.petty_cash_source_journal_id
            if op == 'issue' and source:
                # make it explicit this was money received from the bank (or cash) account,
                # not just a generic "Funds Sent" label
                kind = self.env._("Bank") if source.type == 'bank' else self.env._("Cash")
                detail = self.env._("Received from %(kind)s: %(src)s", kind=kind, src=source.name)
            else:
                detail = labels.get(op, '')
            rows.append(Markup(
                '<tr class="o_pcd_row_%s"><td class="o_pcd_txn_icon"><i class="oi o_pcd_op_%s" data-icon="%s"></i></td>'
                '<td><b>%s</b><div class="text-muted small">%s · %s · %s</div></td>'
                '<td class="text-end o_pcd_%s"><b>%s%s</b></td></tr>') % (
                op, op, OP_ICONS.get(op, 'circle'),
                ln.journal_id.petty_cash_employee_id.name or ln.journal_id.name,
                detail, ln.partner_id.name or ln.move_id.name, self._fmt_date(ln.date),
                'in' if ln.balance >= 0 else 'out', '+ ' if ln.balance >= 0 else '− ', self._money(abs(ln.balance))))
        return Markup('<table class="o_pcd_table o_pcd_recent"><tbody>%s</tbody></table>') % Markup('').join(rows)

    def _render_companies(self):
        """Managers with several companies selected: one line per company, each in its own currency."""
        companies = self.env.companies
        if not self.is_manager or len(companies) < 2:
            return False, False
        Journal = self.env['account.journal'].sudo()
        holders = Journal.search([('is_petty_cash', '=', True), ('company_id', 'in', companies.ids)])
        by_company = holders.grouped('company_id')
        balances = {acc.id: bal for acc, bal in self.env['account.move.line'].sudo()._read_group(
            [('account_id', 'in', holders.default_account_id.ids), ('parent_state', '=', 'posted')],
            ['account_id'], ['balance:sum'])}
        pending = {c.id: (amount, count) for c, amount, count in self.env['hr.expense'].sudo()._read_group(
            [('petty_cash_journal_id', 'in', holders.ids), ('state', '=', 'submitted')],
            ['company_id'], ['total_amount:sum', '__count'])}
        rows = []
        for company in companies.sorted('name'):
            comp_holders = by_company.get(company, Journal)
            cash = sum(balances.get(j.default_account_id.id, 0.0) for j in comp_holders)
            amount, count = pending.get(company.id, (0.0, 0))
            current = Markup(' <span class="o_pcd_tag">%s</span>') % self.env._("current") \
                if company == self.company_id else Markup('')
            rows.append(Markup(
                '<tr><td><b>%s</b>%s</td><td class="text-center">%s</td><td class="text-center">%s</td>'
                '<td class="text-end">%s</td><td class="text-end"><b>%s</b></td></tr>') % (
                company.name, current, company.currency_id.name, len(comp_holders),
                Markup('%s <small class="text-muted">(%s)</small>') % (self._money(amount, company.currency_id), count),
                self._money(cash, company.currency_id)))
        html = Markup(
            '<table class="o_pcd_table"><thead><tr><th>%s</th><th class="text-center">%s</th>'
            '<th class="text-center">%s</th><th class="text-end">%s</th><th class="text-end">%s</th></tr></thead>'
            '<tbody>%s</tbody></table><div class="o_pcd_note">%s</div>') % (
            self.env._("Company"), self.env._("Currency"), self.env._("Holders"), self.env._("Pending approval"),
            self.env._("Cash in hand"), Markup('').join(rows),
            self.env._("Each company in its own currency. Switch company (top right) to open its dashboard."))
        return html, True

    # ------------------------------------------------------------------
    # Drill-downs and quick actions (standard objects)
    # ------------------------------------------------------------------
    def _open(self, xmlid, domain=None, ctx=None, name=None):
        action = self.env['ir.actions.act_window']._for_xml_id(xmlid)
        if domain is not None:
            action['domain'] = domain
        action['context'] = ctx or {}
        if name:
            action['name'] = name
        return action

    def _move_domain(self, operation):
        return [('journal_id', 'in', self._holders(False).ids), ('petty_cash_operation', '=', operation),
                ('state', '=', 'posted')] + self._period_domain()

    def action_open_holders(self):
        return self._open('paseo_ms_petty_cash.action_petty_cash_holder', [('id', 'in', self._holders().ids)])

    def action_open_alert_holders(self):
        holders = self._holders(False).filtered(lambda j: j.petty_cash_status in ('low', 'empty', 'negative'))
        return self._open('paseo_ms_petty_cash.action_petty_cash_holder', [('id', 'in', holders.ids)],
                          name=self.env._("Holders needing attention"))

    def action_open_my_holder(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'account.journal', 'res_id': self.my_journal_id.id,
                'view_mode': 'form', 'target': 'current',
                'views': [(self.env.ref('paseo_ms_petty_cash.view_petty_cash_holder_form').id, 'form')]}

    def action_open_issues(self):
        return self._open('paseo_ms_petty_cash.action_petty_cash_issue', self._move_domain('issue'))

    def action_open_owner_issues(self):
        return self._open(
            'paseo_ms_petty_cash.action_petty_cash_issue',
            self._move_domain('issue') + [('petty_cash_source_journal_id.is_petty_cash_owner', '=', True)],
            name=self.env._("Funds sent from the owner account"))

    def action_open_returns(self):
        return self._open('paseo_ms_petty_cash.action_petty_cash_return', self._move_domain('return'))

    def action_open_transfers(self):
        return self._open('paseo_ms_petty_cash.action_petty_cash_transfer', self._move_domain('transfer'))

    def _expense_action(self, extra, name=None, with_period=True):
        domain = [('petty_cash_journal_id', 'in', self._holders(False).ids)] + extra
        if with_period:
            domain += self._period_domain()
        return self._open('paseo_ms_petty_cash.action_petty_cash_expense', domain,
                          {'petty_cash_mode': True, 'default_payment_mode': 'company_account'}, name=name)

    def action_open_expenses(self):
        return self._expense_action([('state', 'in', SPENT_STATES)])

    def action_open_pending(self):
        return self._expense_action([('state', '=', 'submitted')], self.env._("Approve Expenses"), False)

    def action_open_bills(self):
        return self._open('paseo_ms_petty_cash.action_petty_cash_vendor_bills', [
            ('petty_cash_journal_ids', 'in', self._holders(False).ids), ('move_type', 'in', ('in_invoice', 'in_refund')),
            ('state', '=', 'posted')] + self._period_domain(),
            {'default_move_type': 'in_invoice', 'petty_cash_bill': True})

    def _bills_to_pay_domain(self):
        """Vendor bills of purchase orders of the company that are not paid yet."""
        return [('move_type', '=', 'in_invoice'), ('company_id', '=', self.company_id.id),
                ('is_purchase_bill', '=', True), ('state', '!=', 'cancel'),
                ('payment_state', 'in', ('not_paid', 'partial'))]

    def action_open_purchase_bills(self):
        return self._open('paseo_ms_petty_cash.action_petty_cash_purchase_bills_to_pay',
                          self._bills_to_pay_domain(),
                          {'default_move_type': 'in_invoice', 'petty_cash_bill': True})

    def action_open_bills_todo(self):
        return self.action_open_purchase_bills()

    def action_open_spent(self):
        return self._open('paseo_ms_petty_cash.action_petty_cash_ledger', self._line_domain(
            self._holders(False).default_account_id) + [
            ('move_id.petty_cash_operation', 'in', ('expense', 'purchase'))], name=self.env._("Spent"))

    def action_open_ledger(self):
        return self._open('paseo_ms_petty_cash.action_petty_cash_ledger',
                          self._line_domain(self._holders(False).default_account_id))

    def action_new_issue(self):
        return self._open('paseo_ms_petty_cash.action_petty_cash_fund_wizard')

    def action_bulk_issue(self):
        return self._open('paseo_ms_petty_cash.action_petty_cash_fund_wizard',
                          ctx={'default_journal_ids': self._holders().ids})

    def action_new_transfer(self):
        return self._open('paseo_ms_petty_cash.action_petty_cash_transfer_wizard')

    def action_new_expense(self):
        return self._open('paseo_ms_petty_cash.action_petty_cash_expense_new',
                          ctx={'petty_cash_mode': True, 'default_payment_mode': 'company_account'})

    def action_new_bill(self):
        return self._open('paseo_ms_petty_cash.action_petty_cash_vendor_bill_new',
                          ctx={'default_move_type': 'in_invoice', 'petty_cash_bill': True})

    def action_new_return(self):
        return self._open('paseo_ms_petty_cash.action_petty_cash_return_wizard')

    def action_statement(self):
        ctx = {}
        if self.date_from:
            ctx = {'default_date_from': fields.Date.to_string(self.date_from),
                   'default_date_to': fields.Date.to_string(self.date_to)}
        return self._open('paseo_ms_petty_cash.action_petty_cash_statement_wizard', ctx=ctx)

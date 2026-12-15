# -*- coding: utf-8 -*-
"""Job Number dashboard - plain XML views + SCSS, no custom JavaScript.

* One record per user: it only remembers that user's filters.
* The company is an explicit single-select filter restricted to the companies
  the user is allowed to access. Figures of different companies are never
  added together, because they can be in different currencies.
* Every figure is computed in ONE pass (``_compute_dashboard``) with grouped
  queries on standard objects, so the cost does not grow with the volume.

Margin basis
------------
Gross Margin = Customer Invoices - (Vendor Bills + Expenses + Labour)

Only posted accounting documents and validated timesheets enter the margin, so
it reconciles with the ledger. Sales Orders, Purchase Orders and Receipts are
reported separately as commitments: they are not booked yet.
"""
from collections import defaultdict

from dateutil.relativedelta import relativedelta
from markupsafe import Markup

from odoo import api, fields, models
from odoo.tools import date_utils

MANAGER_GROUP = 'paseo_ms_job_number.group_job_number_manager'
USER_GROUP = 'paseo_ms_job_number.group_job_number_user'

# hr.expense states that represent money actually committed/spent.
EXPENSE_SPENT_STATES = ('approved', 'posted', 'in_payment', 'paid')

MONTHS = ['January', 'February', 'March', 'April', 'May', 'June',
          'July', 'August', 'September', 'October', 'November', 'December']



class JobNumberDashboard(models.Model):
    _name = 'job.number.dashboard'
    _description = 'Job Number Dashboard'
    _rec_name = 'display_title'

    user_id = fields.Many2one('res.users', required=True, default=lambda self: self.env.user,
                              index=True, ondelete='cascade')
    display_title = fields.Char(compute='_compute_role')
    is_manager = fields.Boolean(compute='_compute_role')
    allowed_company_ids = fields.Many2many('res.company', compute='_compute_allowed_companies')

    # ---- filters (remembered per user) -------------------------------
    # Single company at a time: job numbers of two companies can be in two
    # currencies, so their figures must never be summed.
    company_id = fields.Many2one(
        'res.company', string="Company", required=True,
        default=lambda self: self.env.company,
        domain="[('id', 'in', allowed_company_ids)]")
    currency_id = fields.Many2one(related='company_id.currency_id')

    year = fields.Selection(selection='_selection_year', string="Year", required=True,
                            default=lambda self: str(fields.Date.context_today(self).year))
    quarter = fields.Selection(
        [('all', 'All Quarters'), ('1', 'Q1'), ('2', 'Q2'), ('3', 'Q3'), ('4', 'Q4')],
        string="Quarter", required=True, default='all')
    month = fields.Selection(
        [('all', 'All Months')] + [(str(i + 1), name) for i, name in enumerate(MONTHS)],
        string="Month", required=True, default='all')
    job_filter_ids = fields.Many2many(
        'account.analytic.account', string="Job Numbers",
        domain="[('plan_id.is_job_number_plan', '=', True), ('company_id', '=', company_id)]",
        help="Leave empty to include every job number of the company.")
    state_filter = fields.Selection(
        [('all', 'All'), ('draft', 'In use'), ('done', 'Done')],
        string="Status", required=True, default='all')

    date_from = fields.Date(compute='_compute_dates')
    date_to = fields.Date(compute='_compute_dates')
    period_label = fields.Char(compute='_compute_dates')

    # ---- figures (one compute) ---------------------------------------
    kpi_income = fields.Monetary(compute='_compute_dashboard', string="Income")
    kpi_cost = fields.Monetary(compute='_compute_dashboard', string="Cost")
    kpi_margin = fields.Monetary(compute='_compute_dashboard', string="Gross Margin")
    kpi_margin_pct = fields.Float(compute='_compute_dashboard', string="Margin %")
    kpi_invoiced = fields.Monetary(compute='_compute_dashboard', string="Customer Invoices")
    kpi_bills = fields.Monetary(compute='_compute_dashboard', string="Vendor Bills")
    kpi_expense = fields.Monetary(compute='_compute_dashboard', string="Expenses")
    kpi_labour = fields.Monetary(compute='_compute_dashboard', string="Employee Cost")
    kpi_sale_order = fields.Monetary(compute='_compute_dashboard', string="Sales Orders")
    kpi_purchase_order = fields.Monetary(compute='_compute_dashboard', string="Purchase Orders")
    kpi_invoice_count = fields.Integer(compute='_compute_dashboard')
    kpi_bill_count = fields.Integer(compute='_compute_dashboard')
    kpi_expense_count = fields.Integer(compute='_compute_dashboard')
    kpi_labour_hours = fields.Float(compute='_compute_dashboard', string="Hours")
    kpi_so_count = fields.Integer(compute='_compute_dashboard')
    kpi_po_count = fields.Integer(compute='_compute_dashboard')
    kpi_receipt_count = fields.Integer(compute='_compute_dashboard')
    kpi_job_count = fields.Integer(compute='_compute_dashboard')
    kpi_open_count = fields.Integer(compute='_compute_dashboard')
    kpi_loss_count = fields.Integer(compute='_compute_dashboard')
    show_companies = fields.Boolean(compute='_compute_dashboard')

    html_breakdown = fields.Html(compute='_compute_dashboard', sanitize=False)
    html_trend = fields.Html(compute='_compute_dashboard', sanitize=False)
    html_jobs = fields.Html(compute='_compute_dashboard', sanitize=False)
    html_companies = fields.Html(compute='_compute_dashboard', sanitize=False)

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------
    @api.model
    def action_open_dashboard(self):
        dashboard = self.search([('user_id', '=', self.env.uid)], limit=1, order='id')
        if not dashboard:
            dashboard = self.create({'user_id': self.env.uid})
        dashboard._clear_foreign_filters()
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._("Job Number Dashboard"),
            'res_model': self._name,
            'res_id': dashboard.id,
            'view_mode': 'form',
            'views': [(self.env.ref('paseo_ms_job_number.view_job_number_dashboard_form').id, 'form')],
            'target': 'current',
            'context': {'form_view_initial_mode': 'edit'},
        }

    def action_refresh(self):
        self._clear_foreign_filters()
        return True

    def action_reset_filters(self):
        self.write({
            'year': str(fields.Date.context_today(self).year),
            'quarter': 'all', 'month': 'all',
            'job_filter_ids': [(5, 0, 0)], 'state_filter': 'all',
        })
        return True

    def _clear_foreign_filters(self):
        """Drop remembered filters that belong to another company."""
        for rec in self:
            vals = {}
            if rec.company_id not in self.env.companies:
                vals['company_id'] = self.env.company.id
            foreign = rec.job_filter_ids.filtered(
                lambda j: j.company_id != (rec.company_id or self.env.company))
            if foreign:
                vals['job_filter_ids'] = [(3, j.id) for j in foreign]
            if vals:
                rec.write(vals)

    @api.onchange('company_id')
    def _onchange_company_id(self):
        """Job numbers belong to one company: clear a selection of another."""
        for rec in self:
            rec.job_filter_ids = [(3, j.id) for j in rec.job_filter_ids
                                  if j.company_id != rec.company_id]

    # ------------------------------------------------------------------
    # Filters
    # ------------------------------------------------------------------
    @api.model
    def _selection_year(self):
        current = fields.Date.context_today(self).year
        return [('all', self.env._("All Years"))] + [
            (str(y), str(y)) for y in range(current + 1, current - 6, -1)]

    @api.depends_context('uid', 'allowed_company_ids')
    def _compute_allowed_companies(self):
        companies = self.env.companies
        for rec in self:
            rec.allowed_company_ids = companies

    @api.depends_context('uid')
    @api.depends('user_id')
    def _compute_role(self):
        is_manager = self.env.user.has_group(MANAGER_GROUP)
        for rec in self:
            rec.display_title = self.env._("Job Number Dashboard")
            rec.is_manager = is_manager

    @api.depends('year', 'quarter', 'month')
    def _compute_dates(self):
        for rec in self:
            rec.date_from, rec.date_to, rec.period_label = rec._period()

    def _period(self):
        """Year / quarter / month -> (date_from, date_to, label)."""
        self.ensure_one()
        if self.year == 'all':
            return False, False, self.env._("All time")
        year = int(self.year)
        if self.month != 'all':
            start = fields.Date.to_date('%s-%02d-01' % (year, int(self.month)))
            end = date_utils.end_of(start, 'month')
            return start, end, '%s %s' % (self.env._(MONTHS[int(self.month) - 1]), year)
        if self.quarter != 'all':
            start = fields.Date.to_date('%s-%02d-01' % (year, 3 * (int(self.quarter) - 1) + 1))
            end = date_utils.end_of(start + relativedelta(months=2), 'month')
            return start, end, 'Q%s %s' % (self.quarter, year)
        start = fields.Date.to_date('%s-01-01' % year)
        return start, date_utils.end_of(start, 'year'), str(year)

    def _period_domain(self, field='date'):
        return [(field, '>=', self.date_from), (field, '<=', self.date_to)] if self.date_from else []

    # ------------------------------------------------------------------
    # Scope
    # ------------------------------------------------------------------
    def _job_domain(self):
        self.ensure_one()
        domain = [('plan_id.is_job_number_plan', '=', True),
                  ('company_id', '=', self.company_id.id)]
        if self.state_filter != 'all':
            domain.append(('state', '=', self.state_filter))
        selected = self.job_filter_ids.filtered(lambda j: j.company_id == self.company_id)
        if selected:
            domain.append(('id', 'in', selected.ids))
        return domain

    def _jobs(self):
        """Job numbers the current user may read: the access rules decide
        whether that is their own ones or all of them."""
        return self.env['account.analytic.account'].search(self._job_domain(), order='name desc')

    # ------------------------------------------------------------------
    # Document domains - one place that defines what each figure means
    # ------------------------------------------------------------------
    def _invoice_domain(self, jobs, move_types):
        return [('move_type', 'in', move_types), ('state', '=', 'posted'),
                ('company_id', '=', self.company_id.id),
                ('job_number_id', 'in', jobs.ids)] + self._period_domain('invoice_date')

    def _bill_domain(self, jobs):
        domain = self._invoice_domain(jobs, ('in_invoice', 'in_refund'))
        if 'expense_id' in self.env['account.move.line']._fields:
            # Bills generated by expense sheets are already counted as
            # Expenses; excluding them here avoids counting them twice.
            domain += [('line_ids.expense_id', '=', False)]
        return domain

    def _expense_domain(self, jobs):
        return [('state', 'in', EXPENSE_SPENT_STATES),
                ('company_id', '=', self.company_id.id),
                ('job_number_id', 'in', jobs.ids)] + self._period_domain('date')

    def _timesheet_domain(self, jobs):
        projects = self.env['project.project'].sudo().search([('account_id', 'in', jobs.ids)])
        return [('project_id', 'in', projects.ids), ('employee_id', '!=', False),
                ('company_id', '=', self.company_id.id)] + self._period_domain('date')

    def _sale_domain(self, jobs):
        return [('state', '=', 'sale'), ('company_id', '=', self.company_id.id),
                ('job_number_id', 'in', jobs.ids)] + self._period_domain('date_order')

    def _purchase_domain(self, jobs):
        return [('state', 'in', ('purchase', 'done')), ('company_id', '=', self.company_id.id),
                ('job_number_id', 'in', jobs.ids)] + self._period_domain('date_order')

    def _receipt_domain(self, jobs):
        return [('picking_type_code', '=', 'incoming'), ('state', '=', 'done'),
                ('company_id', '=', self.company_id.id),
                ('job_number_id', 'in', jobs.ids)] + self._period_domain('date_done')

    # ------------------------------------------------------------------
    # Single compute
    # ------------------------------------------------------------------
    @api.depends('company_id', 'year', 'quarter', 'month', 'job_filter_ids', 'state_filter',
                 'date_from', 'date_to', 'is_manager')
    @api.depends_context('uid', 'allowed_company_ids')
    def _compute_dashboard(self):
        for rec in self:
            rec.update(rec._dashboard_values())

    def _group_by_job(self, model, domain, amount_field, sign=1, key='job_number_id'):
        """{job_id: (amount, count)} for one kind of document."""
        if model not in self.env:
            return {}
        aggregates = ['__count'] if not amount_field else ['%s:sum' % amount_field, '__count']
        rows = self.env[model].sudo()._read_group(domain, [key], aggregates)
        result = {}
        for row in rows:
            record = row[0]
            if not record:
                continue
            amount = (row[1] or 0.0) * sign if amount_field else 0.0
            result[record.id] = (amount, row[-1])
        return result

    def _dashboard_values(self):
        self.ensure_one()
        jobs = self._jobs()

        invoices = self._group_by_job('account.move', self._invoice_domain(
            jobs, ('out_invoice', 'out_refund')), 'amount_untaxed_signed')
        bills = self._group_by_job('account.move', self._bill_domain(jobs),
                                   'amount_untaxed_signed', sign=-1)
        expenses = self._group_by_job('hr.expense', self._expense_domain(jobs), 'total_amount')
        sales = self._group_by_job('sale.order', self._sale_domain(jobs), 'amount_untaxed')
        purchases = self._group_by_job('purchase.order', self._purchase_domain(jobs), 'amount_untaxed')
        receipts = self._group_by_job('stock.picking', self._receipt_domain(jobs), None)
        labour, hours = self._timesheet_by_job(jobs)

        def total(mapping, index=0):
            return sum(v[index] for v in mapping.values())

        income = total(invoices)
        cost = total(bills) + total(expenses) + total(labour)
        margin = income - cost

        # per job, for the table
        rows = []
        loss = 0
        for job in jobs:
            job_income = invoices.get(job.id, (0.0, 0))[0]
            job_cost = (bills.get(job.id, (0.0, 0))[0]
                        + expenses.get(job.id, (0.0, 0))[0]
                        + labour.get(job.id, (0.0, 0))[0])
            job_margin = job_income - job_cost
            if job_margin < 0:
                loss += 1
            rows.append({
                'job': job,
                'income': job_income,
                'cost': job_cost,
                'margin': job_margin,
                'pct': (job_margin / job_income * 100.0) if job_income else 0.0,
                'count': sum(m.get(job.id, (0.0, 0))[1] for m in
                             (invoices, bills, expenses, sales, purchases, receipts, labour)),
            })
        rows.sort(key=lambda r: -r['income'])

        vals = {
            'kpi_income': income,
            'kpi_cost': cost,
            'kpi_margin': margin,
            'kpi_margin_pct': (margin / income * 100.0) if income else 0.0,
            'kpi_invoiced': income,
            'kpi_bills': total(bills),
            'kpi_expense': total(expenses),
            'kpi_labour': total(labour),
            'kpi_sale_order': total(sales),
            'kpi_purchase_order': total(purchases),
            'kpi_invoice_count': total(invoices, 1),
            'kpi_bill_count': total(bills, 1),
            'kpi_expense_count': total(expenses, 1),
            'kpi_labour_hours': hours,
            'kpi_so_count': total(sales, 1),
            'kpi_po_count': total(purchases, 1),
            'kpi_receipt_count': total(receipts, 1),
            'kpi_job_count': len(jobs),
            'kpi_open_count': len(jobs.filtered(lambda j: j.state == 'draft')),
            'kpi_loss_count': loss,
        }
        vals['html_breakdown'] = self._render_breakdown(vals)
        vals['html_trend'] = self._render_trend(jobs)
        vals['html_jobs'] = self._render_jobs(rows)
        vals['html_companies'], vals['show_companies'] = self._render_companies()
        return vals

    def _timesheet_by_job(self, jobs):
        """Timesheets reach the job through the project's analytic account."""
        Line = self.env['account.analytic.line']
        if 'project_id' not in Line._fields or not jobs:
            return {}, 0.0
        projects = self.env['project.project'].sudo().search([('account_id', 'in', jobs.ids)])
        project_job = {p.id: p.account_id.id for p in projects}
        result, hours = defaultdict(lambda: [0.0, 0]), 0.0
        rows = Line.sudo()._read_group(
            self._timesheet_domain(jobs), ['project_id'],
            ['amount:sum', 'unit_amount:sum', '__count'])
        for project, amount, unit, count in rows:
            job_id = project_job.get(project.id)
            if not job_id:
                continue
            result[job_id][0] += -(amount or 0.0)
            result[job_id][1] += count
            hours += unit or 0.0
        return {k: tuple(v) for k, v in result.items()}, hours

    # ------------------------------------------------------------------
    # HTML blocks (pure markup + SCSS classes)
    # ------------------------------------------------------------------
    def _money(self, amount, currency=None):
        return (currency or self.currency_id).format(amount or 0.0)

    def _empty(self, text, icon='inbox'):
        return Markup('<div class="o_jnd_empty"><i class="oi" data-icon="%s"></i><span>%s</span></div>') % (
            icon, text)

    def _render_breakdown(self, v):
        """Income on the left, the three cost components on the right."""
        groups = [
            (self.env._("Income"), 'in', [
                (self.env._("Customer Invoices"), v['kpi_invoiced'], v['kpi_invoice_count']),
            ]),
            (self.env._("Cost"), 'out', [
                (self.env._("Vendor Bills"), v['kpi_bills'], v['kpi_bill_count']),
                (self.env._("Expenses"), v['kpi_expense'], v['kpi_expense_count']),
                (self.env._("Employee Cost"), v['kpi_labour'], 0),
            ]),
        ]
        top = max([abs(a) for _t, _k, items in groups for _l, a, _c in items] + [1.0])
        blocks = []
        for title, kind, items in groups:
            bars = Markup('').join(Markup(
                '<div class="o_jnd_bar"><span class="o_jnd_bar_label" title="%s">%s</span>'
                '<span class="o_jnd_bar_track"><i class="o_jnd_bar_fill o_jnd_%s" style="width:%.1f%%"></i></span>'
                '<span class="o_jnd_bar_value">%s</span></div>') % (
                label, label, kind, min(100.0, abs(amount) / top * 100.0), self._money(amount))
                for label, amount, _count in items)
            blocks.append(Markup('<div class="o_jnd_bargroup"><h5>%s</h5>%s</div>') % (title, bars))
        return Markup('').join(blocks)

    def _render_trend(self, jobs):
        """Income vs cost per month over the selected period (or last 12 months)."""
        if self.date_from:
            start = date_utils.start_of(self.date_from, 'month')
            end = self.date_to
        else:
            today = fields.Date.context_today(self)
            start = date_utils.start_of(today - relativedelta(months=11), 'month')
            end = today
        months, cursor = [], start
        while cursor <= end and len(months) < 24:
            months.append(cursor)
            cursor += relativedelta(months=1)
        if not months:
            return self._empty(self.env._("No period selected."), 'bar_chart')

        data = {m: [0.0, 0.0] for m in months}

        def collect(domain, date_field, amount_field, slot, sign=1, model='account.move'):
            rows = self.env[model].sudo()._read_group(
                domain, ['%s:month' % date_field], ['%s:sum' % amount_field])
            for key, amount in rows:
                period = key[0] if isinstance(key, (tuple, list)) else key
                if not period:
                    continue
                bucket = data.get(date_utils.start_of(period, 'month'))
                if bucket is not None:
                    bucket[slot] += (amount or 0.0) * sign

        collect(self._invoice_domain(jobs, ('out_invoice', 'out_refund')),
                'invoice_date', 'amount_untaxed_signed', 0)
        collect(self._bill_domain(jobs), 'invoice_date', 'amount_untaxed_signed', 1, sign=-1)
        collect(self._expense_domain(jobs), 'date', 'total_amount', 1, model='hr.expense')
        collect(self._timesheet_domain(jobs), 'date', 'amount', 1, sign=-1,
                model='account.analytic.line')

        top = max([max(abs(i), abs(o)) for i, o in data.values()] + [1.0])
        cols = Markup('').join(Markup(
            '<div class="o_jnd_col"><b class="%s">%s</b><div class="o_jnd_col_bars">'
            '<i class="o_jnd_in" style="height:%.1f%%" title="%s"></i>'
            '<i class="o_jnd_out" style="height:%.1f%%" title="%s"></i>'
            '</div><span>%s</span></div>') % (
            'o_jnd_neg' if (i - o) < 0 else 'o_jnd_pos', self._money(i - o),
            max(i, 0.0) / top * 100.0, self._money(i),
            max(o, 0.0) / top * 100.0, self._money(o),
            m.strftime('%b %y'))
            for m, (i, o) in data.items())
        legend = Markup('<div class="o_jnd_legend"><span><i class="o_jnd_in"></i>%s</span>'
                        '<span><i class="o_jnd_out"></i>%s</span>'
                        '<span class="o_jnd_note">%s</span></div>') % (
            self.env._("Income"), self.env._("Cost"),
            self.env._("The figure above each pair is that month's gross margin."))
        return Markup('<div class="o_jnd_cols">%s</div>%s') % (cols, legend)

    def _render_jobs(self, rows):
        if not rows:
            return self._empty(self.env._("No job number matches these filters."), 'folder_open')
        body = []
        for r in rows[:40]:
            job, margin = r['job'], r['margin']
            state = Markup('<span class="o_jnd_tag o_jnd_tag_%s">%s</span>') % (
                job.state or 'draft',
                self.env._("In use") if job.state == 'draft' else self.env._("Done"))
            body.append(Markup(
                '<tr><td><b>%s</b>%s<div class="text-muted small">%s</div></td>'
                '<td>%s</td><td class="text-center">%s</td>'
                '<td class="text-end">%s</td><td class="text-end">%s</td>'
                '<td class="text-end o_jnd_%s"><b>%s</b></td>'
                '<td class="text-end o_jnd_%s">%s</td></tr>') % (
                job.name, state, job.partner_id.display_name or '',
                job.user_id.name or '', r['count'],
                self._money(r['income']), self._money(r['cost']),
                'neg' if margin < 0 else 'pos', self._money(margin),
                'neg' if margin < 0 else 'pos',
                ('%.1f%%' % r['pct']) if r['income'] else '-'))
        more = Markup('')
        if len(rows) > 40:
            more = Markup('<div class="o_jnd_note">%s</div>') % self.env._(
                "Showing the 40 job numbers with the highest income (%(total)s in total). "
                "Use the Job Numbers filter above to narrow the list.", total=len(rows))
        return Markup(
            '<table class="o_jnd_table"><thead><tr><th>%s</th><th>%s</th>'
            '<th class="text-center">%s</th><th class="text-end">%s</th><th class="text-end">%s</th>'
            '<th class="text-end">%s</th><th class="text-end">%s</th></tr></thead>'
            '<tbody>%s</tbody></table>%s') % (
            self.env._("Job Number"), self.env._("Responsible"), self.env._("Documents"),
            self.env._("Income"), self.env._("Cost"), self.env._("Gross Margin"),
            self.env._("Margin %"), Markup('').join(body), more)

    def _render_companies(self):
        """Managers with several companies allowed: one line per company, each
        in its own currency. Amounts of different currencies are never added."""
        companies = self.env.companies
        if not self.is_manager or len(companies) < 2:
            return False, False
        Analytic = self.env['account.analytic.account']
        jobs = Analytic.search([('plan_id.is_job_number_plan', '=', True),
                                ('company_id', 'in', companies.ids)])
        by_company = jobs.grouped('company_id')
        invoiced = {c.id: a for c, a in self.env['account.move'].sudo()._read_group(
            [('move_type', 'in', ('out_invoice', 'out_refund')), ('state', '=', 'posted'),
             ('job_number_id', 'in', jobs.ids)], ['company_id'], ['amount_untaxed_signed:sum'])}
        billed = {c.id: a for c, a in self.env['account.move'].sudo()._read_group(
            [('move_type', 'in', ('in_invoice', 'in_refund')), ('state', '=', 'posted'),
             ('job_number_id', 'in', jobs.ids)], ['company_id'], ['amount_untaxed_signed:sum'])}
        rows = []
        for company in companies.sorted('name'):
            income = invoiced.get(company.id, 0.0) or 0.0
            cost = -(billed.get(company.id, 0.0) or 0.0)
            current = Markup(' <span class="o_jnd_tag">%s</span>') % self.env._("current") \
                if company == self.company_id else Markup('')
            rows.append(Markup(
                '<tr><td><b>%s</b>%s</td><td class="text-center">%s</td>'
                '<td class="text-center">%s</td><td class="text-end">%s</td>'
                '<td class="text-end">%s</td><td class="text-end o_jnd_%s"><b>%s</b></td></tr>') % (
                company.name, current, company.currency_id.name,
                len(by_company.get(company, Analytic)),
                self._money(income, company.currency_id),
                self._money(cost, company.currency_id),
                'neg' if (income - cost) < 0 else 'pos',
                self._money(income - cost, company.currency_id)))
        html = Markup(
            '<table class="o_jnd_table"><thead><tr><th>%s</th><th class="text-center">%s</th>'
            '<th class="text-center">%s</th><th class="text-end">%s</th>'
            '<th class="text-end">%s</th><th class="text-end">%s</th></tr></thead><tbody>%s</tbody>'
            '</table><div class="o_jnd_note">%s</div>') % (
            self.env._("Company"), self.env._("Currency"), self.env._("Job Numbers"),
            self.env._("Invoiced"), self.env._("Billed"), self.env._("Gross Margin"),
            Markup('').join(rows),
            self.env._("Each company in its own currency, invoices and bills only. "
                       "Pick a company above to open its full dashboard."))
        return html, True

    # ------------------------------------------------------------------
    # Drill downs - open the standard Odoo list of the underlying records
    # ------------------------------------------------------------------
    def _open(self, model, domain, name, view_mode='list,form'):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': name,
            'res_model': model,
            'domain': domain,
            'view_mode': view_mode,
            'context': {'create': False, 'default_company_id': self.company_id.id},
            'target': 'current',
        }

    def action_open_jobs(self):
        return self._open('account.analytic.account', [('id', 'in', self._jobs().ids)],
                          self.env._("Job Numbers"))

    def action_open_invoices(self):
        return self._open('account.move', self._invoice_domain(
            self._jobs(), ('out_invoice', 'out_refund')), self.env._("Customer Invoices"))

    def action_open_bills(self):
        return self._open('account.move', self._bill_domain(self._jobs()),
                          self.env._("Vendor Bills"))

    def action_open_expenses(self):
        return self._open('hr.expense', self._expense_domain(self._jobs()),
                          self.env._("Expenses"))

    def action_open_timesheets(self):
        return self._open('account.analytic.line', self._timesheet_domain(self._jobs()),
                          self.env._("Timesheets"))

    def action_open_sales(self):
        return self._open('sale.order', self._sale_domain(self._jobs()),
                          self.env._("Sales Orders"))

    def action_open_purchases(self):
        return self._open('purchase.order', self._purchase_domain(self._jobs()),
                          self.env._("Purchase Orders"))

    def action_open_receipts(self):
        return self._open('stock.picking', self._receipt_domain(self._jobs()),
                          self.env._("Receipts"))

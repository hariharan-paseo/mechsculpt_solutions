# -*- coding: utf-8 -*-
# Part of Paseo. See LICENSE file for full copyright and licensing details.

from odoo import Command, models, fields, api, _
from odoo.exceptions import UserError, ValidationError
from .job_number_tools import job_number_enforced


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    job_number_id = fields.Many2one(
        'account.analytic.account',
        string='Job number',
        copy=False,
        readonly=True,
    )

    def action_confirm(self):
        # The job number must exist before super() runs, because super()
        # creates the project and the analytic lines.
        if job_number_enforced():
            for order in self.filtered(lambda o: not o.job_number_id):
                order._create_job_number()
        return super().action_confirm()

    # ------------------------------------------------------------------
    # Job number creation
    # ------------------------------------------------------------------
    def _get_job_number_sequence(self):
        """Return this company's sequence, creating it on first use."""
        self.ensure_one()
        company = self.company_id
        Sequence = self.env['ir.sequence'].sudo()
        sequence = Sequence.search([
            ('code', '=', 'job.number'),
            ('company_id', '=', company.id),
        ], limit=1)
        if not sequence:
            sequence = Sequence.create({
                'name': _('Job Number - %s', company.name),
                'code': 'job.number',
                'implementation': 'no_gap',
                'padding': 4,
                'number_increment': 1,
                'number_next': 1,
                'use_date_range': True,
                'suffix': '-%(range_year)s',
                'company_id': company.id,
            })
        return sequence

    def _get_next_job_number(self):
        self.ensure_one()
        company = self.company_id
        if not company.job_number_prefix:
            raise UserError(_(
                "Please configure the Job Number Prefix on company '%s' "
                "before confirming sales orders.", company.name,
            ))
        number = self._get_job_number_sequence().next_by_id()
        return '%s-%s' % (company.job_number_prefix, number)

    def _get_job_number_analytic_plan(self):
        self.ensure_one()
        plan = self.env['account.analytic.plan']._get_job_number_plan(self.company_id)
        if not plan:
            raise UserError(_(
                "No Job Number analytic plan is configured for company '%s'.\n"
                "Please flag one analytic plan of this company as 'Job Number Plan'.",
                self.company_id.name,
            ))
        return plan

    def _create_job_number(self):
        self.ensure_one()
        plan = self._get_job_number_analytic_plan()
        name = self._get_next_job_number()
        analytic_account = self.env['account.analytic.account'].sudo().create({
            'name': name,
            'company_id': self.company_id.id,
            'partner_id': self.partner_id.id,
            'plan_id': plan.id,
            'user_id': (self.user_id or self.env.user).id,
            'job_number_type': [Command.set(
                self.env['hr.work.location']._get_onsite_location(self.company_id).ids)],
        })
        self.job_number_id = analytic_account

        self.order_line._apply_job_number_distribution()
        return analytic_account

    # ------------------------------------------------------------------
    # Use the job number instead of Odoo's per-order "S000xx" account
    # ------------------------------------------------------------------
    def _get_or_create_analytic_account(self, plan_id):
        self.ensure_one()
        if self.job_number_id:
            return self.job_number_id
        return super()._get_or_create_analytic_account(plan_id)

    # ------------------------------------------------------------------
    # Invoicing
    # ------------------------------------------------------------------
    def _prepare_invoice(self):
        vals = super()._prepare_invoice()
        if self.job_number_id:
            vals['job_number_id'] = self.job_number_id.id
        return vals

    @api.model
    def _get_invoice_grouping_keys(self):
        # Never merge orders with different job numbers into one invoice.
        # If the upgrade says this method doesn't exist, delete this override.
        return super()._get_invoice_grouping_keys() + ['job_number_id']


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    # ------------------------------------------------------------------
    # Project creation: use the job number as the project's account
    # ------------------------------------------------------------------
    def _timesheet_create_project_prepare_values(self):
        values = super()._timesheet_create_project_prepare_values()
        job = self.order_id.job_number_id
        if job:
            auto_account = self.env['account.analytic.account'].browse(
                values.get('account_id')).exists()
            values['account_id'] = job.id
            # Remove the "S000xx - Customer" account Odoo just created.
            # Only when the order had no project account before, so an
            # existing project's account is never deleted.
            if (auto_account and auto_account != job
                    and not self.order_id.project_account_id
                    and not auto_account.line_ids):
                try:
                    with self.env.cr.savepoint():
                        auto_account.sudo().unlink()
                except Exception:
                    pass  # leave it if something still references it
        return values

    def _timesheet_create_project(self):
        project = super()._timesheet_create_project()
        job = self.order_id.job_number_id
        if job and project and project.account_id != job:
            project.sudo().account_id = job
        return project

    # ------------------------------------------------------------------
    # Analytic distribution
    # ------------------------------------------------------------------
    @api.depends('product_id', 'order_id.partner_id', 'order_id.job_number_id')
    def _compute_analytic_distribution(self):
        super()._compute_analytic_distribution()
        self._apply_job_number_distribution()

    def _apply_job_number_distribution(self):
        """Put the order's job account (100%) into the line distribution,
        replacing any other account of the same job plan."""
        AnalyticAccount = self.env['account.analytic.account'].sudo()
        plan_accounts_cache = {}
        for line in self:
            job = line.order_id.job_number_id
            if line.display_type or not job:
                continue
            if job.plan_id.id not in plan_accounts_cache:
                plan_accounts_cache[job.plan_id.id] = set(
                    AnalyticAccount.search([('plan_id', '=', job.plan_id.id)]).ids
                )
            plan_account_ids = plan_accounts_cache[job.plan_id.id]

            distribution = {}
            for key, percentage in (line.analytic_distribution or {}).items():
                ids = {int(i) for i in key.split(',')}
                if not ids & plan_account_ids:      # keep other plans' entries
                    distribution[key] = percentage
            distribution[str(job.id)] = 100
            if distribution != (line.analytic_distribution or {}):
                line.analytic_distribution = distribution

    @api.constrains('analytic_distribution', 'order_id', 'display_type')
    def _check_job_number_analytic_distribution(self):
        for line in self:
            job = line.order_id.job_number_id
            if not job or line.display_type:
                continue
            account_ids = {
                int(i)
                for key in (line.analytic_distribution or {})
                for i in key.split(',')
            }
            if job.id not in account_ids:
                raise ValidationError(_(
                    "Analytic distribution is mandatory on all order lines of %(order)s.\n"
                    "Please add the job number %(job)s to the line '%(line)s'.",
                    order=line.order_id.name,
                    job=job.name,
                    line=line.name or line.product_id.display_name,
                ))

# -*- coding: utf-8 -*-
from odoo import models, fields, api


class HrExpense(models.Model):
    _inherit = 'hr.expense'

    job_number_plan_id = fields.Many2one(
        related='company_id.job_number_plan_id', string='Job Number Plan',
    )
    job_number_id = fields.Many2one(
        'account.analytic.account', string='Job Number',
        copy=True, tracking=True, index='btree_not_null',
        domain="[('plan_id', '=', job_number_plan_id), ('state', '=', 'draft')]",
        check_company=True,
    )

    @api.depends('job_number_id')
    def _compute_analytic_distribution(self):
        super()._compute_analytic_distribution()
        for expense in self:
            job = expense.job_number_id
            if not job:
                continue
            Account = self.env['account.analytic.account']
            cleaned = {}
            # Drop any previous account from the job plan, keep other plans.
            # Keys can be combined like "12,34" for multi-plan distributions.
            for key, pct in (expense.analytic_distribution or {}).items():
                others = [
                    i for i in map(int, key.split(','))
                    if Account.browse(i).plan_id.root_id != job.plan_id.root_id
                ]
                if others:
                    cleaned[','.join(map(str, others))] = pct
            cleaned[str(job.id)] = 100.0
            expense.analytic_distribution = cleaned
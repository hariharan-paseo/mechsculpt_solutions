# -*- coding: utf-8 -*-
from odoo import models, fields, api, _
from odoo.exceptions import UserError
from .job_number_tools import job_number_enforced


class AccountMove(models.Model):
    _inherit = 'account.move'

    job_number_plan_id = fields.Many2one(
        related='company_id.job_number_plan_id', string='Job Number Plan'
    )
    job_number_id = fields.Many2one(
        'account.analytic.account', string='Job Number',
        copy=True, tracking=True, index='btree_not_null',
        domain="[('plan_id', '=', job_number_plan_id), ('state', '=', 'draft')]",
        check_company=True,
    )
    

    def _post(self, soft=True):
        if not job_number_enforced():
            return super()._post(soft=soft)
        for move in self.filtered(lambda m: m.is_invoice(include_receipts=True)):
            if not move.job_number_id:
                raise UserError(_(
                    "Please select a Job Number on %s before posting.",
                    move.display_name,
                ))
        return super()._post(soft=soft)


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    @api.depends('move_id.job_number_id')
    def _compute_analytic_distribution(self):
        super()._compute_analytic_distribution()
        for line in self:
            job = line.move_id.job_number_id
            if line.display_type != 'product' or not job:
                continue
            distribution = dict(line.analytic_distribution or {})
            # Drop any previous account from the job plan, keep other plans.
            # Keys can be combined like "12,34" for multi-plan distributions.
            cleaned = {}
            for key, pct in distribution.items():
                ids = [int(i) for i in key.split(',')]
                others = [
                    i for i in ids
                    if self.env['account.analytic.account'].browse(i).plan_id.root_id
                    != job.plan_id.root_id
                ]
                if others:
                    cleaned[','.join(map(str, others))] = pct
            cleaned[str(job.id)] = 100.0
            line.analytic_distribution = cleaned

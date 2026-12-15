# -*- coding: utf-8 -*-
from odoo import models, fields, api, _
from odoo.exceptions import ValidationError


class AccountAnalyticPlan(models.Model):
    _inherit = 'account.analytic.plan'
    
    is_job_number_plan = fields.Boolean(
        string='Job Number Plan', copy=False,
        help="Analytic plan used to create job number analytic accounts "
             "for the company. Only one plan per company can be flagged.",
    )
    company_id = fields.Many2one(
        'res.company', string='Company',
        default=lambda self: self.env.company,
    )

    @api.constrains('is_job_number_plan', 'company_id')
    def _check_job_number_plan(self):
        for plan in self.filtered('is_job_number_plan'):
            if not plan.company_id:
                raise ValidationError(_(
                    "The Job Number Plan '%s' must belong to a company.", plan.name
                ))
            duplicate = self.sudo().search([
                ('is_job_number_plan', '=', True),
                ('company_id', '=', plan.company_id.id),
                ('id', '!=', plan.id),
            ], limit=1)
            if duplicate:
                raise ValidationError(_(
                    "Company '%(company)s' already has a Job Number Plan ('%(plan)s'). "
                    "Only one plan per company can be flagged.",
                    company=plan.company_id.name, plan=duplicate.name,
                ))

    @api.model
    def _get_job_number_plan(self, company):
        return self.sudo().search([
            ('is_job_number_plan', '=', True),
            ('company_id', '=', company.id),
        ], limit=1)

    


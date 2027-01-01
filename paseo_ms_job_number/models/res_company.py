# -*- coding: utf-8 -*-

from odoo import models, fields, api, _
from odoo.exceptions import ValidationError


class ResCompany(models.Model):
    _inherit = 'res.company'

    job_number_prefix = fields.Char(string='Job Number Prefix',help="Prefix used for job numbers, e.g. ABS -> ABS-0001-2026 "
             "or JB-HYM -> JB-HYM-0001-2026. Letters, numbers, hyphens and underscores.")
    job_number_plan_id = fields.Many2one('account.analytic.plan', string='Job Number Plan')

    _job_number_prefix_uniq = models.Constraint(
        'UNIQUE(job_number_prefix)',
        'The Job Number Prefix must be unique across companies!',
    )

    @api.model_create_multi
    def create(self, vals_list):
        companies = super().create(vals_list)
        self.env['hr.work.location']._create_job_number_types(companies)
        return companies

    @api.constrains('job_number_prefix')
    def _check_job_number_prefix(self):
        for company in self:
            prefix = company.job_number_prefix
            if prefix and not prefix.replace('_', '').replace('-', '').isalnum():
                raise ValidationError(
                    _("Job Number Prefix can only contain letters, numbers, hyphens (-) and underscores.")
                )

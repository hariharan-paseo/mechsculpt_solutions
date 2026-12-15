# -*- coding: utf-8 -*-
from dateutil.relativedelta import relativedelta

from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


class HrVersion(models.Model):
    _inherit = 'hr.version'

    hrms_ot_mode = fields.Selection([
        ('company', 'Company default'),
        ('policy', 'Multiplier policy'),
        ('fixed_hourly', 'Fixed rate per hour'),
        ('fixed_amount', 'Fixed monthly amount'),
    ], string='Overtime Pay Mode', default='company', groups='hr_payroll.group_hr_payroll_user', tracking=True,
        help="Company default: flat company OT rate if configured, otherwise the multiplier policy.\n"
             "Fixed monthly amount: a fixed OT payment whenever approved OT exists in the month "
             "(documentation staff).")
    hrms_ot_fixed_hourly_rate = fields.Float(string='Fixed OT Rate / hour', groups='hr_payroll.group_hr_payroll_user')
    hrms_ot_fixed_amount = fields.Float(string='Fixed OT Amount / month', groups='hr_payroll.group_hr_payroll_user')
    @api.constrains('contract_date_start', 'contract_date_end', 'company_id')
    def _check_hrms_contract_duration(self):
        for rec in self:
            months = rec.company_id.hrms_contract_months
            if not (months and rec.contract_date_start and rec.contract_date_end):
                continue
            latest = rec.contract_date_start + relativedelta(months=months, days=-1)
            if rec.contract_date_end > latest:
                raise ValidationError(_(
                    "%(company)s contracts are limited to %(months)s months. "
                    "For a contract starting %(start)s the end date cannot be after %(latest)s.",
                    company=rec.company_id.name, months=months,
                    start=rec.contract_date_start, latest=latest))

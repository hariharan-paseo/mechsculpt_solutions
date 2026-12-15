# -*- coding: utf-8 -*-
from odoo import api, fields, models
from datetime import datetime, timedelta


class HrPayslip(models.Model):
    _inherit = 'hr.payslip'

    hrms_ot_hours = fields.Float(compute='_compute_hrms_ot', string='Approved OT Hours',
                                 groups='hr_payroll.group_hr_payroll_user')
    hrms_ot_amount = fields.Float(compute='_compute_hrms_ot', string='OT Amount',
                                  groups='hr_payroll.group_hr_payroll_user')
    hrms_ot_excess_hours = fields.Float(compute='_compute_hrms_ot', string='OT Hours above Allowed Hours',
                                        groups='hr_payroll.group_hr_payroll_user')
    hrms_ot_excess_amount = fields.Float(compute='_compute_hrms_ot', string='Suggested Value of Excess OT',
                                         groups='hr_payroll.group_hr_payroll_user')
    hrms_monday_double_days = fields.Integer(compute='_compute_hrms_monday_double', string='Double-Pay Mondays',
                                             groups='hr_payroll.group_hr_payroll_user')
    hrms_monday_double_amount = fields.Float(compute='_compute_hrms_monday_double', string='Monday Double Pay',
                                             groups='hr_payroll.group_hr_payroll_user')

    # models/hr_payslip.py  (add method)
    @api.depends('employee_id', 'date_from', 'date_to', 'version_id',
                 'company_id.hrms_sunday_double_monday', 'company_id.hrms_ot_day_divisor')
    def _compute_hrms_monday_double(self):
        Request = self.env['hr.overtime.request'].sudo()
        for slip in self:
            slip.hrms_monday_double_days = 0
            slip.hrms_monday_double_amount = 0.0
            company = slip.company_id
            if not (company.hrms_sunday_double_monday and slip.employee_id and slip.date_from and slip.date_to):
                continue
            requests = Request.search([
                ('employee_id', '=', slip.employee_id.id), ('state', '=', 'approved'),
                ('date', '>=', slip.date_from - timedelta(days=1)), ('date', '<=', slip.date_to)])
            mondays = {r.date + timedelta(days=1) for r in requests if r.date.weekday() == 6}
            days = len([m for m in mondays if slip.date_from <= m <= slip.date_to])
            if not days:
                continue
            day_salary = (slip.version_id.sudo().wage or 0.0) / (company.hrms_ot_day_divisor or 26.0)
            slip.hrms_monday_double_days = days
            slip.hrms_monday_double_amount = round(days * day_salary, 2)

    @api.depends('employee_id', 'date_from', 'date_to', 'version_id', 'company_id.hrms_ot_monthly_cap')
    def _compute_hrms_ot(self):
        Request = self.env['hr.overtime.request'].sudo()
        for slip in self:
            slip.hrms_ot_hours = slip.hrms_ot_amount = slip.hrms_ot_excess_hours = slip.hrms_ot_excess_amount = 0.0
            if not (slip.employee_id and slip.date_from and slip.date_to):
                continue
            requests = Request.search([
                ('employee_id', '=', slip.employee_id.id), ('state', '=', 'approved'),
                ('date', '>=', slip.date_from), ('date', '<=', slip.date_to)], order='start_datetime')
            if not requests:
                continue
            version = slip.version_id.sudo()
            company = slip.company_id
            mode = requests[0]._hrms_mode(slip.employee_id, version)
            total_hours = sum(req._hrms_paid_hours() for req in requests)
            slip.hrms_ot_hours = total_hours
            if mode == 'fixed_amount':
                slip.hrms_ot_amount = version.hrms_ot_fixed_amount
                continue
            cap = company.hrms_ot_monthly_cap
            running, normal_amt, excess_amt, excess_hrs = 0.0, 0.0, 0.0, 0.0
            for req in requests:
                hours = req._hrms_paid_hours()
                per_hour = (req.amount / hours) if hours else 0.0
                allowed = hours if not cap else max(min(hours, cap - running), 0.0)
                over = hours - allowed
                normal_amt += allowed * per_hour
                excess_amt += over * per_hour
                excess_hrs += over
                running += hours
            # OT up to the cap is paid as OT; hours above the cap are only reported here and the
            # payroll person allocates them (Allocate Excess OT button).
            slip.hrms_ot_amount = round(normal_amt, 2)
            slip.hrms_ot_excess_hours = excess_hrs
            slip.hrms_ot_excess_amount = round(excess_amt, 2)

    def action_hrms_allocate_excess_ot(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': 'Allocate Excess OT',
            'res_model': 'hrms.ot.excess.allocate', 'view_mode': 'form', 'target': 'new',
            'context': {'default_payslip_id': self.id},
        }

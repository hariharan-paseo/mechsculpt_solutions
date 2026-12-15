# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError


class ResCompany(models.Model):
    _inherit = 'res.company'

    # ---- Document expiry alerts -------------------------------------------------
    hrms_expiry_notice_days = fields.Integer(
        string='Expiry Notice Alert Before (Days)', default=15,
        help="Employees are e-mailed this many days before a work permit / medical certificate expires.")
    hrms_expiry_cc_partner_ids = fields.Many2many(
        'res.partner', 'hrms_company_expiry_cc_rel', 'company_id', 'partner_id',
        string='Expiry Alert CC', help="Contacts copied on every document-expiry e-mail.")

    # ---- Contract -------------------------------------------------------------------
    hrms_contract_months = fields.Integer(
        string='Contract Duration (Months)', default=0,
        help="If set, a contract end date later than start + this many months is rejected "
             "(PT Mechsculpt: 3). 0 = no limit.")

    # ---- Overtime -----------------------------------------------------------------------
    hrms_ot_approver_id = fields.Many2one(
        'res.users', string='Overtime Approver',
        help="Receives the monthly overtime list for approval.")
    hrms_ot_hourly_divisor = fields.Float(
        string='Monthly Allocated Overtime', default=0.0,
        help="Hourly rate = monthly basic / divisor (Indonesia: 173). If 0, the weekly hours of the "
             "employee's schedule are used: basic x 12 / (52 x weekly hours).")
    hrms_ot_fixed_hourly_rate = fields.Float(
        string='Fixed Overtime Rate (Per Hour)', default=0.0,
        help="If set, employees whose OT mode is 'Company default' are paid this flat rate per OT hour "
             "(India: 100 per hour). 0 = use the multiplier policy.")
    hrms_ot_monthly_cap = fields.Float(
        string='Monthly allowed OT (hours)', default=0.0,
        help="OT hours above this per month are paid as allowance (PTE: 60). 0 = no cap.")
    hrms_ot_policy_ids = fields.One2many('hr.overtime.rate', 'company_id', string='OT Policy')

    # ---- Work schedule (shifts) ------------------------------------------------------
    hrms_shift_ids = fields.One2many('hr.company.shift', 'company_id', string='Work Schedule')
    hrms_calendar_id = fields.Many2one('resource.calendar', string='Generated Working Schedule', readonly=True, copy=False)

    hrms_ot_day_divisor = fields.Float(string='OT Day-Salary Divisor', default=30.0, help="Day salary = monthly basic / this divisor.")
    hrms_sunday_double_monday = fields.Boolean(
        string='Double Pay after Sunday Work',
        help="If an employee has approved overtime on a Sunday, the following Monday is paid as double day salary.")

    hrms_payday = fields.Integer(
        string='Pay Day (day of next month)', default=7,
        help="Printed as PAY DAY on the salary slip when the payslip has no payment date.")

    def action_hrms_apply_schedule(self):
        """Create/refresh a working schedule from the shift lines, make it the company default and
        select it on the employees that were using the previous company default."""
        moved = 0
        for company in self:
            if not company.hrms_shift_ids:
                raise UserError(_("Add at least one shift line first."))
            vals = []
            for shift in company.hrms_shift_ids:
                for day in range(int(shift.day_from), int(shift.day_to) + 1):
                    parts = [(shift.hour_from, shift.hour_to)]
                    if shift.break_from and shift.break_to:
                        parts = [(shift.hour_from, shift.break_from), (shift.break_to, shift.hour_to)]
                    for h_from, h_to in parts:
                        vals.append((0, 0, {'dayofweek': str(day),
                                            'hour_from': h_from, 'hour_to': h_to}))
            previous_default = company.resource_calendar_id
            cal = company.hrms_calendar_id
            if cal:
                cal.write({'attendance_ids': [(5, 0, 0)] + vals})
            else:
                cal = self.env['resource.calendar'].create({
                    'name': _("%s - Working Schedule", company.name), 'company_id': company.id,
                    'attendance_ids': vals})
                company.hrms_calendar_id = cal
            company.resource_calendar_id = cal
            moved += company._hrms_assign_calendar(cal, previous_default)
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'title': _('Working schedule updated'),
            'message': _('Weekly hours: %(hours)s. Employees switched to the new schedule: %(count)s',
                         hours=', '.join('%s: %.2f' % (c.name, c.hrms_calendar_id.hours_per_week) for c in self),
                         count=moved),
            'type': 'success',
            'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}}}

    def _hrms_assign_calendar(self, calendar, previous_default):
        """Point the company's employees (and their current contract version) at the generated
        schedule. Only employees still on the company's previous default schedule are moved, so
        custom schedules (part-time, flexible hours = no schedule) are left untouched."""
        self.ensure_one()
        if not previous_default or previous_default == calendar:
            return 0
        employees = self.env['hr.employee'].sudo().search([
            ('company_id', '=', self.id), ('resource_calendar_id', '=', previous_default.id)])
        if employees:
            employees.write({'resource_calendar_id': calendar.id})
        return len(employees)

    def action_hrms_load_defaults(self):
        """One-click defaults taken from the Mechsculpt task sheet, by company country."""
        Rate = self.env['hr.overtime.rate']
        indo = self.env.ref('base.id', raise_if_not_found=False)
        for company in self:
            code = company.country_id.code
            vals, lines = {}, []
            if code == 'SG':
                vals = dict(hrms_ot_monthly_cap=60.0, hrms_expiry_notice_days=15)
                lines = [('normal', 'all', 0, 0, 1.5), ('sunday', 'all', 0, 0, 2.0), ('public_holiday', 'all', 0, 0, 2.0)]
            elif code == 'ID':
                vals = dict(hrms_contract_months=3, hrms_ot_hourly_divisor=173.0, hrms_expiry_notice_days=15)
                lines = [('normal', 'include', 0, 1, 1.5), ('normal', 'include', 1, 0, 2.0)]
                for dt in ('sunday', 'public_holiday'):
                    lines += [(dt, 'include', 0, 7, 2.0), (dt, 'include', 7, 8, 3.0), (dt, 'include', 8, 0, 4.0)]
                # Non-Indonesian staff follow the Singapore norm
                lines += [('normal', 'exclude', 0, 0, 1.5), ('sunday', 'exclude', 0, 0, 2.0),
                          ('public_holiday', 'exclude', 0, 0, 2.0)]
            elif code == 'IN':
                vals = dict(hrms_ot_fixed_hourly_rate=100.0, hrms_expiry_notice_days=15)
                lines = [('normal', 'all', 0, 0, 1.5), ('sunday', 'all', 0, 0, 2.0), ('public_holiday', 'all', 0, 0, 2.0)]
            if vals:
                company.write(vals)
            if lines and not company.hrms_ot_policy_ids:
                for day, mode, h_from, h_to, mult in lines:
                    Rate.create({
                        'company_id': company.id, 'day_type': day, 'nationality_mode': mode,
                        'country_ids': [(6, 0, indo.ids)] if (mode != 'all' and indo) else False,
                        'hour_from': h_from, 'hour_to': h_to, 'multiplier': mult,
                    })
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'title': _('HRMS defaults loaded'), 'message': _('Review the values and OT policy lines.'),
            'type': 'success'}}


class HrCompanyShift(models.Model):
    _name = 'hr.company.shift'
    _description = 'Company Shift Line'
    _order = 'company_id, day_from, hour_from'

    company_id = fields.Many2one('res.company', required=True, ondelete='cascade', index=True)
    name = fields.Char(string='Shift', required=True, default='Regular')
    day_from = fields.Selection([('0', 'Monday'), ('1', 'Tuesday'), ('2', 'Wednesday'), ('3', 'Thursday'),
                                 ('4', 'Friday'), ('5', 'Saturday'), ('6', 'Sunday')], required=True, default='0')
    day_to = fields.Selection([('0', 'Monday'), ('1', 'Tuesday'), ('2', 'Wednesday'), ('3', 'Thursday'),
                               ('4', 'Friday'), ('5', 'Saturday'), ('6', 'Sunday')], required=True, default='4')
    hour_from = fields.Float(string='Start Time', required=True, default=8.0)
    hour_to = fields.Float(string='End Time', required=True, default=17.0)
    break_from = fields.Float(string='Break Start', help="Optional. Leave 0 for no break.")
    break_to = fields.Float(string='Break End')
    hours_per_day = fields.Float(compute='_compute_hours', string='Hours / Day')
    weekly_hours = fields.Float(compute='_compute_hours', string='Hours / Week')

    @api.depends('day_from', 'day_to', 'hour_from', 'hour_to', 'break_from', 'break_to')
    def _compute_hours(self):
        for rec in self:
            brk = (rec.break_to - rec.break_from) if (rec.break_from and rec.break_to) else 0.0
            rec.hours_per_day = max(rec.hour_to - rec.hour_from - brk, 0.0)
            days = max(int(rec.day_to) - int(rec.day_from) + 1, 0)
            rec.weekly_hours = rec.hours_per_day * days

    @api.constrains('day_from', 'day_to', 'hour_from', 'hour_to', 'break_from', 'break_to')
    def _check_shift(self):
        for rec in self:
            if int(rec.day_to) < int(rec.day_from):
                raise ValidationError(_("'To day' cannot be before 'From day'."))
            if rec.hour_to <= rec.hour_from or rec.hour_to > 24:
                raise ValidationError(_("End time must be after start time."))
            if (rec.break_from or rec.break_to) and not (rec.hour_from < rec.break_from < rec.break_to < rec.hour_to):
                raise ValidationError(_("The break must lie inside the shift."))

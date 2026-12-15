# -*- coding: utf-8 -*-
from datetime import timedelta

import pytz

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Domain

PROTECTED = {'state', 'amount', 'monthly_id'}


class HrOvertimeRequest(models.Model):
    _name = 'hr.overtime.request'
    _description = 'Overtime Request'
    _inherit = ['mail.thread']
    _order = 'start_datetime desc, id desc'

    def _domain_project_id(self):
        domain = Domain([('allow_timesheets', '=', True), ('is_template', '=', False)])
        domain &= Domain('privacy_visibility', 'in', ['employees', 'portal']) | Domain('message_partner_ids', 'in', [self.env.user.partner_id.id])
        return domain

    def _domain_job_number(self):
        """Job numbers = analytic accounts that have a timesheetable project the user can see."""
        return Domain('project_ids', 'any', self._domain_project_id())

    name = fields.Char(default='/', copy=False, readonly=True)
    employee_id = fields.Many2one(
        'hr.employee', required=True, index=True, tracking=True,
        default=lambda s: s.env.user.employee_id)
    company_id = fields.Many2one('res.company', related='employee_id.company_id', store=True, index=True)
    start_datetime = fields.Datetime(string='OT Start', required=True, tracking=True)
    end_datetime = fields.Datetime(string='OT End', tracking=True)
    date = fields.Date(compute='_compute_date', store=True, index=True)
    hours = fields.Float(compute='_compute_hours', store=True, string='OT Hours')
    approved_hours = fields.Float(string='Approved OT Hours', copy=False)
    day_type = fields.Selection([
        ('normal', 'Normal working day'),
        ('sunday', 'Sunday / rest day'),
        ('public_holiday', 'Public holiday / festival'),
    ], compute='_compute_day_type', store=True, readonly=False, tracking=True)
    reason = fields.Char(string='Work Done / Reason')
    site = fields.Char(string='Site / Location', tracking=True,
                       help="Where the overtime was worked (e.g. Guindy site). Entered in the mobile app.")
    refuse_reason = fields.Char(string='Refusal Reason', tracking=True, copy=False,
                                help="Shown to the employee in the mobile app when the overtime is refused.")
    job_number = fields.Many2one(
        'account.analytic.account', string='Job Number', tracking=True, index=True,
        domain=_domain_job_number,
        help="Analytic account of the project (job) the overtime was worked on.")
    state = fields.Selection([
        ('draft', 'Draft'), ('submitted', 'Submitted'),
        ('approved', 'Approved'), ('refused', 'Refused')],
        default='draft', tracking=True, copy=False)
    monthly_id = fields.Many2one('hr.overtime.monthly', string='Monthly List', copy=False, index=True, ondelete='set null')
    amount = fields.Float(string='OT Amount', copy=False, groups='hr_payroll.group_hr_payroll_user')
    is_running = fields.Boolean(compute='_compute_hours', store=True)
    source = fields.Selection([('web', 'Backoffice'), ('app', 'Mobile App')], default='web', readonly=True)
    project_id = fields.Many2one('project.project', string='Project', compute='_compute_project_id', store=True,
                                 readonly=True, index=True, help="Project of the selected job number / task.")
    task_id = fields.Many2one('project.task', string='Task', tracking=True,
                              domain="[('allow_timesheets', '=', True), ('project_id.account_id', '=', job_number), "
                                     "('has_template_ancestor', '=', False)]")
    timesheet_id = fields.Many2one('account.analytic.line', string='Timesheet', copy=False, readonly=True, ondelete='set null')

    # models/hr_overtime_request.py  (add method)
    def _hrms_day_salary(self, employee, version):
        divisor = employee.company_id.hrms_ot_day_divisor or 26.0
        return (version.wage or 0.0) / divisor

    def _hrms_create_timesheet(self):
        Timesheet = self.env['account.analytic.line'].sudo()
        for rec in self.sudo():
            project = rec.project_id
            hours = rec._hrms_paid_hours()
            if rec.timesheet_id or not project or not hours:
                continue
            label = _("Overtime %(ref)s", ref=rec.name)
            if rec.reason:
                label += ": %s" % rec.reason
            ts = Timesheet.create({
                'name': label,
                'date': rec.date,
                'employee_id': rec.employee_id.id,
                'unit_amount': hours,
                'project_id': project.id,
                'account_id': (rec.job_number or project.account_id).id,
                'task_id': rec.task_id.id or False,
                'company_id': rec.company_id.id,
                'timesheet_type': 'overtime',
            })
            rec._set(timesheet_id=ts.id)

    def _hrms_paid_hours(self):
        """Hours used for pay, timesheets and the monthly cap: the approved hours, falling back to
        the actual hours for older entries where approved hours were never filled in."""
        self.ensure_one()
        return self.approved_hours or self.hours

    def _hrms_remove_timesheet(self):
        self.sudo().mapped('timesheet_id').unlink()

    @api.depends('job_number', 'task_id')
    def _compute_project_id(self):
        Project = self.env['project.project'].sudo()
        for rec in self:
            if rec.task_id.project_id:
                rec.project_id = rec.task_id.project_id
            elif rec.job_number:
                if rec.project_id.account_id != rec.job_number:
                    rec.project_id = Project.search([
                        ('account_id', '=', rec.job_number.id), ('allow_timesheets', '=', True),
                        ('is_template', '=', False)], order='id', limit=1)
            elif rec.job_number != rec._origin.job_number:  # job cleared by the user
                rec.project_id = False
            # else: keep the project of entries created before job numbers existed

    @api.onchange('job_number')
    def _onchange_job_number(self):
        if self.task_id and self.task_id.project_id.account_id != self.job_number:
            self.task_id = False

    @api.onchange('task_id')
    def _onchange_task_id(self):
        if self.task_id and not self.job_number:
            self.job_number = self.task_id.project_id.account_id

    @api.constrains('job_number', 'task_id')
    def _check_job_task(self):
        for rec in self:
            if rec.task_id and rec.job_number and rec.task_id.project_id.account_id != rec.job_number:
                raise ValidationError(_("Task %(task)s does not belong to job number %(job)s.",
                                        task=rec.task_id.display_name, job=rec.job_number.display_name))

    @api.onchange('hours')
    def onchange_hours(self):
        if self.hours:
            self.approved_hours = self.hours

    # ------------------------------------------------------------------ computes
    def _tz(self, employee):
        return pytz.timezone(employee.tz or self.env.user.tz or 'UTC')

    @api.depends('start_datetime', 'employee_id')
    def _compute_date(self):
        for rec in self:
            if rec.start_datetime and rec.employee_id:
                rec.date = pytz.utc.localize(rec.start_datetime).astimezone(self._tz(rec.employee_id)).date()
            else:
                rec.date = False

    @api.depends('start_datetime', 'end_datetime')
    def _compute_hours(self):
        for rec in self:
            rec.is_running = bool(rec.start_datetime and not rec.end_datetime)
            if rec.start_datetime and rec.end_datetime:
                rec.hours = max((rec.end_datetime - rec.start_datetime).total_seconds() / 3600.0, 0.0)
            else:
                rec.hours = 0.0

    @api.depends('date', 'employee_id')
    def _compute_day_type(self):
        Leaves = self.env['resource.calendar.leaves'].sudo()
        for rec in self:
            if not (rec.date and rec.employee_id):
                rec.day_type = 'normal'
                continue
            emp = rec.employee_id.sudo()
            tz = self._tz(emp)
            day_start = tz.localize(fields.Datetime.to_datetime(rec.date)).astimezone(pytz.utc).replace(tzinfo=None)
            day_end = day_start + timedelta(days=1)
            holiday = Leaves.search_count([
                ('resource_id', '=', False),
                ('company_id', 'in', [emp.company_id.id, False]),
                ('calendar_id', 'in', [emp.resource_calendar_id.id, False]),
                ('date_from', '<', day_end), ('date_to', '>', day_start)])
            if holiday:
                rec.day_type = 'public_holiday'
            elif rec.date.weekday() == 6:
                rec.day_type = 'sunday'
            else:
                rec.day_type = 'normal'

    # ------------------------------------------------------------------ constraints / ORM
    @api.constrains('start_datetime', 'end_datetime', 'employee_id')
    def _check_times(self):
        for rec in self:
            if rec.end_datetime and rec.end_datetime <= rec.start_datetime:
                raise ValidationError(_("OT end must be after OT start."))
            if rec.state != 'refused':
                clash = self.search_count([
                    ('id', '!=', rec.id), ('employee_id', '=', rec.employee_id.id), ('state', '!=', 'refused'),
                    ('start_datetime', '<', rec.end_datetime or rec.start_datetime),
                    '|', ('end_datetime', '=', False), ('end_datetime', '>', rec.start_datetime)])
                if clash:
                    raise ValidationError(_("This overtime overlaps another overtime entry of the same employee."))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', '/') == '/':
                vals['name'] = self.env['ir.sequence'].next_by_code('hr.overtime.request') or '/'
            if not self.env.context.get('hrms_ot_internal'):
                for key in PROTECTED:
                    vals.pop(key, None)
        return super().create(vals_list)

    def write(self, vals):
        internal = self.env.context.get('hrms_ot_internal')
        if PROTECTED & set(vals) and not internal:
            raise AccessError(_("Use the buttons to change the overtime status."))
        if not internal and not self.env.user.has_group('hr.group_hr_user'):
            # the OT approver may adjust the approved hours and write why an entry is refused
            approver_edit = set(vals) <= {'approved_hours', 'refuse_reason'} and all(
                rec.state in ('submitted', 'refused') and rec.company_id.hrms_ot_approver_id == self.env.user
                for rec in self)
            if not approver_edit and any(rec.state != 'draft' for rec in self):
                raise UserError(_("Only draft overtime can be edited."))
        res = super().write(vals)
        if 'approved_hours' in vals and not internal:
            approved = self.filtered(lambda r: r.state == 'approved')
            if approved:
                approved._hrms_compute_amount()
                for rec in approved.sudo().filtered('timesheet_id'):
                    rec.timesheet_id.unit_amount = rec._hrms_paid_hours()
        return res

    def unlink(self):
        if any(rec.state in ('approved',) for rec in self):
            raise UserError(_("Approved overtime cannot be deleted."))
        return super().unlink()

    # ------------------------------------------------------------------ workflow
    def _set(self, **vals):
        self.with_context(hrms_ot_internal=True).write(vals)

    def action_submit(self):
        for rec in self:
            if not rec.end_datetime:
                raise UserError(_("Stop the overtime (set OT End) before submitting."))
            if rec.state != 'draft':
                continue
        drafts = self.filtered(lambda r: r.state == 'draft')
        for rec in drafts.filtered(lambda r: not r.approved_hours):
            rec._set(approved_hours=rec.hours)
        drafts._set(state='submitted')

    def action_reset_draft(self):
        recs = self.filtered(lambda r: r.state in ('submitted', 'refused'))
        recs._hrms_remove_timesheet()
        recs._set(state='draft', amount=0.0)

    def _check_approver(self):
        user = self.env.user
        if user.has_group('hr.group_hr_manager'):
            return
        for rec in self:
            if rec.company_id.hrms_ot_approver_id != user:
                raise AccessError(_("Only the monthly OT approver (%s) can approve or refuse overtime.",
                                    rec.company_id.hrms_ot_approver_id.name or _('not configured')))

    def action_approve(self):
        self._check_approver()
        recs = self.sudo().filtered(lambda r: r.state == 'submitted')
        recs._set(state='approved')
        recs._hrms_compute_amount()
        recs._hrms_create_timesheet()


    def action_approve_sudo(self):
        """Used by the monthly list after its own approver check."""
        recs = self.sudo().filtered(lambda r: r.state == 'submitted')
        recs._set(state='approved')
        recs._hrms_compute_amount()
        recs._hrms_create_timesheet()

    def action_refuse(self):
        self._check_approver()
        recs = self.sudo().filtered(lambda r: r.state in ('submitted', 'approved'))
        recs._hrms_remove_timesheet()
        recs._set(state='refused', amount=0.0)

    # ------------------------------------------------------------------ amounts
    def _hrms_hourly_base(self, employee, version):
        company = employee.company_id
        if version.wage_type == 'hourly' and version.hourly_wage:
            return version.hourly_wage
        divisor = company.hrms_ot_hourly_divisor
        if not divisor:
            weekly = version.resource_calendar_id.hours_per_week or employee.resource_calendar_id.hours_per_week or 44.0
            divisor = weekly * 52.0 / 12.0
        return (version.wage or 0.0) / divisor

    def _hrms_mode(self, employee, version):
        mode = version.hrms_ot_mode or 'company'
        if mode == 'company':
            mode = 'fixed_hourly' if employee.company_id.hrms_ot_fixed_hourly_rate else 'policy'
        return mode

    def _hrms_compute_amount(self):
        Rate = self.env['hr.overtime.rate'].sudo()
        for rec in self.sudo().sorted(lambda r: (r.employee_id.id, r.start_datetime)):
            emp = rec.employee_id
            version = emp.version_id
            mode = rec._hrms_mode(emp, version)
            if mode == 'fixed_amount':
                amount = 0.0   # paid as a fixed monthly amount on the payslip
            elif mode == 'fixed_hourly':
                amount = rec._hrms_paid_hours() * (version.hrms_ot_fixed_hourly_rate or emp.company_id.hrms_ot_fixed_hourly_rate)
            else:
                earlier = self.sudo().search([
                    ('employee_id', '=', emp.id), ('date', '=', rec.date), ('day_type', '=', rec.day_type),
                    ('state', 'in', ('submitted', 'approved')), ('start_datetime', '<', rec.start_datetime)])
                amount = Rate._amount_for(emp, rec.day_type, sum(e._hrms_paid_hours() for e in earlier),
                                          rec._hrms_paid_hours(),
                                          rec._hrms_hourly_base(emp, version), day_salary=rec._hrms_day_salary(emp, version))
            rec.with_context(hrms_ot_internal=True).write({'amount': round(amount, 2)})

    # ------------------------------------------------------------------ mobile app helpers
    @api.model
    def api_start(self, reason=False):
        emp = self.env.user.employee_id
        if not emp:
            raise UserError(_("Your user is not linked to an employee."))
        if self.search_count([('employee_id', '=', emp.id), ('end_datetime', '=', False), ('state', '=', 'draft')]):
            raise UserError(_("You already have a running overtime. Stop it first."))
        return self.create({'employee_id': emp.id, 'start_datetime': fields.Datetime.now(),
                            'reason': reason, 'source': 'app'})

    @api.model
    def api_stop(self, submit=True):
        emp = self.env.user.employee_id
        rec = self.search([('employee_id', '=', emp.id), ('end_datetime', '=', False), ('state', '=', 'draft')], limit=1)
        if not rec:
            raise UserError(_("No running overtime found."))
        rec.write({'end_datetime': fields.Datetime.now()})
        if submit:
            rec.action_submit()
        return rec

    def view_timesheet(self):
        self.ensure_one()
        if not self.timesheet_id:
            raise UserError(_("No timesheet was created for this overtime."))
        return {
            'name': _('Timesheet'),
            'type': 'ir.actions.act_window',
            'res_model': 'account.analytic.line',
            'view_mode': 'list,form',
            'res_id': self.timesheet_id.id,
            'domain': [('id', '=', self.timesheet_id.id)],
            'context': {
                'create': False,
                'edit': False,
                'delete': False,
            }
        }

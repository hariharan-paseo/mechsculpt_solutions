# -*- coding: utf-8 -*-
"""
Requests the mobile app sends to HR:
    forgot PIN, forgot password, change PIN (logged for history), account deletion,
    permission and break (a timesheet is created when HR approves), and
    "Contact HR" (a free message with a reason; HR replies in the HR note).

HR handles them in  Employees > Mobile App Requests.
"""
import pytz

from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError

REQUEST_TYPES = [
    ('forgot_pin', 'Forgot PIN'),
    ('forgot_password', 'Forgot Password'),
    ('change_pin', 'Change PIN'),
    ('account_deletion', 'Account Deletion'),
    ('permission', 'Permission'),
    ('break', 'Break'),
    ('contact_hr', 'Contact HR'),
]
TIME_TYPES = ('permission', 'break')     # requests with a time range + timesheet


class MechMobileRequest(models.Model):
    _name = 'mech.mobile.request'
    _description = 'Mobile App Employee Request'
    _order = 'create_date desc, id desc'

    name = fields.Char(compute='_compute_name', store=True)
    reference = fields.Char(compute='_compute_reference', store=True, index=True,
                            help="Reference shown to the employee in the app, e.g. HR-4530.")
    request_type = fields.Selection(REQUEST_TYPES, string='Request', required=True, index=True)
    employee_id = fields.Many2one('hr.employee', string='Employee', required=True,
                                  ondelete='cascade', index=True,
                                  context={'active_test': False})
    company_id = fields.Many2one('res.company', string='Company', required=True, index=True)
    state = fields.Selection([
        ('pending', 'Pending'),
        ('done', 'Done'),
        ('rejected', 'Rejected'),
    ], default='pending', required=True, index=True)
    reason = fields.Text(string='Employee Note')
    contact = fields.Char(string='Entered In App',
                          help="Email or mobile number the employee typed in the app.")
    ip_address = fields.Char(string='IP Address')
    hr_note = fields.Text(string='HR Note')
    processed_by = fields.Many2one('res.users', string='Processed By', readonly=True)
    processed_date = fields.Datetime(string='Processed On', readonly=True)

    # ---- permission / break ---------------------------------------------------
    is_time_request = fields.Boolean(compute='_compute_is_time_request')
    start_datetime = fields.Datetime(string='From')
    end_datetime = fields.Datetime(string='To')
    date = fields.Date(compute='_compute_date', store=True, index=True)
    hours = fields.Float(compute='_compute_hours', store=True)
    job_id = fields.Many2one('account.analytic.account', string='Job Number', index=True,
                             help="Job picked in the app (optional).")
    project_id = fields.Many2one(
        'project.project', string='Project', compute='_compute_project_id', store=True, readonly=False,
        domain="[('allow_timesheets', '=', True)]",
        help="Project the timesheet is logged on: the job's project, else the company's "
             "Permission / Break Project. HR can change it before approving.")
    task_id = fields.Many2one('project.task', string='Task',
                              domain="[('project_id', '=', project_id), ('allow_timesheets', '=', True)]")
    timesheet_id = fields.Many2one('account.analytic.line', string='Timesheet', copy=False,
                                   readonly=True, ondelete='set null')

    @api.depends('request_type', 'employee_id')
    def _compute_name(self):
        labels = dict(REQUEST_TYPES)
        for req in self:
            req.name = '%s - %s' % (labels.get(req.request_type, ''), req.employee_id.name or '')

    @api.depends('create_date')
    def _compute_reference(self):
        for req in self:
            req.reference = 'HR-%04d' % req.id if req.id else False

    @api.depends('request_type')
    def _compute_is_time_request(self):
        for req in self:
            req.is_time_request = req.request_type in TIME_TYPES

    def _tz(self):
        return pytz.timezone(self.employee_id.tz or self.env.user.tz or 'UTC')

    @api.depends('start_datetime', 'employee_id')
    def _compute_date(self):
        for req in self:
            if req.start_datetime:
                req.date = pytz.utc.localize(req.start_datetime).astimezone(req._tz()).date()
            else:
                req.date = False

    @api.depends('start_datetime', 'end_datetime')
    def _compute_hours(self):
        for req in self:
            if req.start_datetime and req.end_datetime:
                req.hours = max((req.end_datetime - req.start_datetime).total_seconds() / 3600.0, 0.0)
            else:
                req.hours = 0.0

    @api.model
    def _project_for_job(self, job, company=None):
        """Project of a job (analytic account) that timesheets can be logged on, or an empty recordset.

        A job order is an analytic account; its project is the one whose Analytic Account is that job.
        Projects of the request's company (or of no company) come first, then the lowest id.
        """
        Project = self.env['project.project'].sudo()
        if not job:
            return Project
        domain = [('account_id', '=', job.id), ('allow_timesheets', '=', True), ('is_template', '=', False)]
        if company:
            domain.append(('company_id', 'in', [company.id, False]))
        return Project.search(domain, order='id', limit=1)

    @api.depends('job_id', 'company_id', 'request_type')
    def _compute_project_id(self):
        for req in self:
            if req.request_type not in TIME_TYPES:
                req.project_id = False
                continue
            project = self._project_for_job(req.job_id, req.company_id)
            req.project_id = project or req.company_id.sudo().mobile_request_project_id

    @api.model_create_multi
    def create(self, vals_list):
        # Permission / break from the app: the project always follows the job that was sent,
        # even when the caller also sent a project_id of its own (HR can still change it later).
        for vals in vals_list:
            if vals.get('request_type') in TIME_TYPES and vals.get('job_id'):
                job = self.env['account.analytic.account'].sudo().browse(vals['job_id'])
                company = self.env['res.company'].browse(vals['company_id']) if vals.get('company_id') else None
                project = self._project_for_job(job, company)
                if project and not vals.get('project_id'):
                    vals['project_id'] = project.id
        return super().create(vals_list)

    @api.onchange('project_id')
    def _onchange_project_id(self):
        if self.task_id and self.task_id.project_id != self.project_id:
            self.task_id = False

    @api.constrains('request_type', 'start_datetime', 'end_datetime', 'employee_id', 'state')
    def _check_time_range(self):
        for req in self.filtered(lambda r: r.request_type in TIME_TYPES):
            if not req.start_datetime or not req.end_datetime:
                raise ValidationError(_("Permission and break requests need a start and end time."))
            if req.end_datetime <= req.start_datetime:
                raise ValidationError(_("End time must be after start time."))
            if req.state == 'rejected':
                continue
            clash = self.search_count([
                ('id', '!=', req.id),
                ('employee_id', '=', req.employee_id.id),
                ('request_type', 'in', TIME_TYPES),
                ('state', '!=', 'rejected'),
                ('start_datetime', '<', req.end_datetime),
                ('end_datetime', '>', req.start_datetime),
            ])
            if clash:
                raise ValidationError(_("This time overlaps another permission or break request of %s.",
                                        req.employee_id.name))

    # ---- workflow -------------------------------------------------------------
    def _close(self, state):
        self.write({
            'state': state,
            'processed_by': self.env.user.id,
            'processed_date': fields.Datetime.now(),
        })

    def _create_timesheet(self):
        Timesheet = self.env['account.analytic.line'].sudo()
        for req in self.sudo():
            if req.timesheet_id:
                continue
            project = req.project_id
            if not project:
                raise UserError(_(
                    "Set a project on request \"%s\" before approving it, or set a "
                    "Permission / Break Project on the company (Companies > HR Settings).", req.name))
            tz = req._tz()
            local = lambda dt: pytz.utc.localize(dt).astimezone(tz).strftime('%H:%M')
            label = "%s %s-%s" % (dict(REQUEST_TYPES)[req.request_type],
                                  local(req.start_datetime), local(req.end_datetime))
            if req.reason:
                label += ": %s" % req.reason
            timesheet = Timesheet.create({
                'name': label,
                'date': req.date,
                'employee_id': req.employee_id.id,
                'unit_amount': req.hours,
                'project_id': project.id,
                'account_id': project.account_id.id,
                'task_id': req.task_id.id or False,
                'company_id': req.company_id.id,
                'timesheet_type': req.request_type,
            })
            req.timesheet_id = timesheet

    def action_done(self):
        '''
        Forgot PIN / password: set the new PIN or password on the employee first
        (button "Open Employee"), then mark the request done.
        Permission / break: creates the timesheet for that time.
        Account deletion: archives the employee, removes PIN, app password and
        every mobile login token.
        '''
        if self.filtered(lambda r: r.state != 'pending'):
            raise UserError(_("Only pending requests can be completed."))
        self.filtered(lambda r: r.request_type in TIME_TYPES)._create_timesheet()
        for req in self.filtered(lambda r: r.request_type == 'account_deletion'):
            employee = req.employee_id.sudo()
            employee._mobile_revoke_tokens()
            employee.write({'pin': False, 'mobile_password_hash': False,
                           'mobile_password_plain': False, 'active': False})
        self._close('done')

    def action_reject(self):
        '''Pending requests can be rejected; approved permission / break too (removes the timesheet).'''
        if self.filtered(lambda r: r.state == 'rejected' or
                         (r.state == 'done' and r.request_type not in TIME_TYPES)):
            raise UserError(_("Only pending requests (or approved permission / break) can be rejected."))
        self.sudo().mapped('timesheet_id').unlink()
        self._close('rejected')

    def action_open_employee(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'hr.employee',
            'res_id': self.employee_id.id,
            'view_mode': 'form',
            'target': 'current',
        }

    def action_view_timesheet(self):
        self.ensure_one()
        if not self.timesheet_id:
            raise UserError(_("No timesheet was created for this request."))
        return {
            'name': _('Timesheet'),
            'type': 'ir.actions.act_window',
            'res_model': 'account.analytic.line',
            'view_mode': 'list,form',
            'domain': [('id', '=', self.timesheet_id.id)],
            'context': {'create': False},
        }

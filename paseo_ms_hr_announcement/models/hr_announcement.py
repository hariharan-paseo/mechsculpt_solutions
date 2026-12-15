from datetime import timedelta

from odoo import api, fields, models,_
from odoo.exceptions import UserError, ValidationError
from odoo.fields import Domain
from odoo.tools.rendering_tools import parse_inline_template

AUDIENCES = [
    ('company', 'The Whole Company'),
    ('department', 'Departments'),
    ('job', 'Job Positions'),
    ('tag', 'Employee Tags'),
    ('employee', 'Employees'),
]

class HrAnnouncement(models.Model):
    """ A notice to the employees of a company, of departments, of job positions, of tags, or to some employees:
    published, it reaches each of them, who read it and, when asked, acknowledge it. """
    _name = 'hr.announcement'
    _inherit = ['mail.thread']
    _description = 'Announcement'
    _order = 'pinned desc, date_start desc, id desc'

    name = fields.Char(string='Title', required=True, translate=True, tracking=True)
    body = fields.Html(translate=True, sanitize_style=True)
    check_points = fields.Html(translate=True, sanitize_style=True,string='Check Points')
    attachment_ids = fields.Many2many('ir.attachment', string='Attachments')
    pinned = fields.Boolean(string='Important', tracking=True,
                            help='Shown first and highlighted, in My HR and in the top bar.')
    requires_ack = fields.Boolean(string='Requires Acknowledgement', tracking=True,
                                  help='Each employee confirms they have read and understood it.')
    remind_after_days = fields.Integer(
        string='Remind After (Days)',
        help='Remind once the employees who have not acknowledged it after that many days; 0 for no reminder.')
    date_start = fields.Datetime(string='Show From', required=True, default=fields.Datetime.now, tracking=True,
                                 help='Published on that day: later, the announcement is scheduled until then.')
    date_end = fields.Date(string='Show Until', tracking=True, help='Expires after that day; empty to keep it.')
    state = fields.Selection([
        ('draft', 'Draft'),
        ('scheduled', 'Scheduled'),
        ('published', 'Published'),
        ('expired', 'Expired'),
    ], required=True, default='draft', index=True, tracking=True, copy=False)
    date_published = fields.Datetime(string='Published On', readonly=True, copy=False)
    date_reminded = fields.Datetime(string='Reminded On', readonly=True, copy=False)
    recipient_ids = fields.One2many('hr.announcement.read', 'announcement_id', string='Recipients', copy=False)
    recipient_count = fields.Integer(compute='_compute_rates', string='Number of Recipients')
    read_count = fields.Integer(compute='_compute_rates', string='Read')
    ack_count = fields.Integer(compute='_compute_rates', string='Acknowledged')
    read_rate = fields.Float(compute='_compute_rates', string='Read (%)')
    ack_rate = fields.Float(compute='_compute_rates', string='Acknowledged (%)')
    my_state = fields.Selection([('unread', 'Unread'), ('read', 'Read'), ('acknowledged', 'Acknowledged')],
                                compute='_compute_my_state', search='_search_my_state', string='My Status')

    company_id = fields.Many2one('res.company', required=True, index=True,
                                 default=lambda self: self.env.company)
    audience = fields.Selection(AUDIENCES, required=True, default='company')
    department_ids = fields.Many2many('hr.department', string='Departments',
                                      help='Their sub-departments included.')
    job_ids = fields.Many2many('hr.job', string='Job Positions')
    category_ids = fields.Many2many('hr.employee.category', string='Employee Tags')
    employee_ids = fields.Many2many('hr.employee', string='Employees')
    audience_count = fields.Integer(compute='_compute_audience_count', string='Employees Reached')
    master_id = fields.Many2one('announcement.master',string='Announcement Type',tracking=True)

    # Approval Flow
    approval_state = fields.Selection([
        ('draft', 'Draft'),
        ('to_approve', 'Waiting for Approval'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    ], string='Approval Status',
        default='draft',
        tracking=True,
        copy=False
    )

    # Publish / Unpublish
    publication_state = fields.Selection([
        ('unpublished', 'Unpublish'),
        ('published', 'Publish'),
    ], string='Publication',
        default='published',
        tracking=True,
        copy=False
    )

    def _check_announcement_approver(self):
        if self.env.user.id not in  self.master_id.approver_ids.ids:
            raise UserError(
                _('You are not allowed to approve/reject announcements.')
            )
    # Submit for Approval
    def action_submit_approval(self):
        for record in self:
            if record.approval_state not in ('draft', 'rejected'):
                raise UserError(
                    _('Only draft or rejected announcements can be submitted.')
                )

            record.write({
                'approval_state': 'to_approve',
            })

    # Approve
    def action_approve(self):
        self._check_announcement_approver()
        for record in self:
            if record.approval_state != 'to_approve':
                raise UserError(
                    _('Only announcements waiting for approval can be approved.')
                )

            record.approval_state = 'approved'

    # Reject
    def action_reject(self):
        self._check_announcement_approver()
        for record in self:
            if record.approval_state != 'to_approve':
                raise UserError(
                    _('Only announcements waiting for approval can be rejected.')
                )

            record.write({
                'approval_state': 'rejected',
            })


    @api.depends('audience', 'department_ids', 'job_ids', 'category_ids', 'employee_ids', 'company_id')
    def _compute_audience_count(self):
        for record in self:
            record.audience_count = len(record._audience())

    def _audience_domain(self):
        """ :return: the domain of the employees reached, or None when nobody is """
        self.ensure_one()
        domain = [('company_id', '=', self.company_id.id)]
        if self.audience == 'department':
            if not self.department_ids:
                return None
            domain.append(('department_id', 'child_of', self.department_ids.ids))
        elif self.audience == 'job':
            domain.append(('job_id', 'in', self.job_ids.ids))
        elif self.audience == 'tag':
            domain.append(('category_ids', 'in', self.category_ids.ids))
        elif self.audience == 'employee':
            domain.append(('id', 'in', self.employee_ids.ids))
        return domain

    def _audience(self):
        """ :return: the employees reached """
        self.ensure_one()
        Employee = self.env['hr.employee'].sudo()
        domain = self._audience_domain()
        return Employee.search(domain) if domain is not None else Employee

    def _in_audience(self, employees):
        """ :return: the employees of `employees` the record reaches """
        self.ensure_one()
        domain = self._audience_domain()
        if domain is None or not employees:
            return self.env['hr.employee']
        return self.env['hr.employee'].sudo().search(domain + [('id', 'in', employees.ids)])

    @api.depends('recipient_ids.read_date', 'recipient_ids.ack_date')
    def _compute_rates(self):
        for announcement in self:
            lines = announcement.sudo().recipient_ids
            count = len(lines)
            announcement.recipient_count = count
            announcement.read_count = len(lines.filtered('read_date'))
            announcement.ack_count = len(lines.filtered('ack_date'))
            announcement.read_rate = announcement.read_count / count * 100 if count else 0.0
            announcement.ack_rate = announcement.ack_count / count * 100 if count else 0.0

    def _my_lines(self):
        return self.env['hr.announcement.read'].sudo().search(
            [('announcement_id', 'in', self.ids), ('employee_id.user_id', '=', self.env.uid)])

    @api.depends_context('uid')
    def _compute_my_state(self):
        lines = {line.announcement_id: line for line in self._my_lines()}
        for announcement in self:
            line = lines.get(announcement)
            announcement.my_state = (line.ack_date and 'acknowledged') or (line.read_date and 'read') or \
                ('unread' if line else False)

    def _search_my_state(self, operator, value):
        if operator not in ('=', 'in'):
            raise UserError(self.env._('Search My Status with = or in.'))
        values = [value] if operator == '=' else value
        states = {
            'unread': Domain('read_date', '=', False),
            'read': Domain('read_date', '!=', False) & Domain('ack_date', '=', False),
            'acknowledged': Domain('ack_date', '!=', False),
        }
        wanted = [states[state] for state in values if state in states]
        if not wanted:
            return [('id', '=', False)]
        lines = self.env['hr.announcement.read'].sudo().search(
            Domain('employee_id.user_id', '=', self.env.uid) & Domain.OR(wanted))
        return [('id', 'in', lines.announcement_id.ids)]

    @api.constrains('date_start', 'date_end')
    def _check_dates(self):
        for announcement in self:
            if announcement.date_end and announcement.date_end < announcement.date_start.date():
                raise ValidationError(self.env._('The announcement %s ends after it starts.', announcement.name))

    @api.constrains('audience', 'department_ids', 'job_ids', 'category_ids', 'employee_ids')
    def _check_publisher(self):
        """ HR publishes to anyone; a department manager only to the departments they manage. """
        # constraints run as the super user: the rights of the user decide, not the sudo
        if self.env.user._is_superuser() or self.env.user.has_group('hr.group_hr_user'):
            return
        managed = self._managed_departments()
        for announcement in self:
            if announcement.audience != 'department' or not announcement.department_ids or \
                    announcement.department_ids - managed:
                names = ', '.join(managed.mapped('name')) or self.env._('none')
                raise ValidationError(self.env._('As a department manager, address your announcements to the '
                                                 'departments you manage: %s.', names))

    @api.model
    def _managed_departments(self):
        managed = self.env['hr.department'].sudo().search([('manager_id.user_id', '=', self.env.uid)])
        return self.env['hr.department'].sudo().search([('id', 'child_of', managed.ids)])


    def action_acknowledge(self):
        lines = self._my_lines()
        if not lines:
            raise UserError(self.env._('This announcement is not addressed to you.'))
        now = fields.Datetime.now()
        lines.filtered(lambda line: not line.read_date).write({'read_date': now})
        lines.filtered(lambda line: not line.ack_date).write({'ack_date': now})
        return True

    def action_publish(self):
        now = fields.Datetime.now()
        self.filtered(lambda a: a.date_start > now).write({'state': 'scheduled'})
        self.filtered(lambda a: a.date_start <= now)._publish()
        return True

    def _publish(self):
        for announcement in self.sudo():
            employees = announcement._audience()
            announcement.write({'state': 'published', 'date_published': fields.Datetime.now(),
                                'recipient_ids': [(0, 0, {'employee_id': employee.id}) for employee in employees]})


    def action_draft(self):
        """ Back to draft, before it is published. """
        if any(announcement.state != 'scheduled' for announcement in self):
            raise UserError(self.env._('Only a scheduled announcement goes back to draft: a published one is '
                                       'archived.'))
        self.write({'state': 'draft'})
        return True


class HrAnnouncementRead(models.Model):
    """ An employee an announcement reached: when they read it, when they acknowledged it. """
    _name = 'hr.announcement.read'
    _description = 'Announcement Recipient'
    _check_company_auto = True
    _order = 'announcement_id, employee_id'

    announcement_id = fields.Many2one('hr.announcement', required=True, ondelete='cascade', index=True,
                                      check_company=True)
    employee_id = fields.Many2one('hr.employee', required=True, ondelete='cascade', index=True, check_company=True)
    department_id = fields.Many2one(related='employee_id.department_id', store=True)
    company_id = fields.Many2one(related='announcement_id.company_id', store=True)
    read_date = fields.Datetime(string='Read On')
    ack_date = fields.Datetime(string='Acknowledged On')
    is_read = fields.Boolean(compute='_compute_is', store=True, aggregator='sum')
    is_acknowledged = fields.Boolean(compute='_compute_is', store=True, aggregator='sum')

    _announcement_employee_uniq = models.Constraint('UNIQUE(announcement_id, employee_id)',
                                                    'An announcement reaches an employee once.')

    @api.depends('read_date', 'ack_date')
    def _compute_is(self):
        for line in self:
            line.is_read = bool(line.read_date)
            line.is_acknowledged = bool(line.ack_date)

class AnnouncementMaster(models.Model):
    _name = 'announcement.master'
    _description = 'Announcement Master'
    _inherit = ['mail.thread']
    _order = 'name'

    name = fields.Char(string='Name', required=True)
    model_id = fields.Selection(selection='_list_all_models', string='Model', required=True)
    company_id = fields.Many2one('res.company', required=True, index=True,default=lambda self: self.env.company)
    active = fields.Boolean(default=True)
    approver_ids = fields.Many2many('res.users', string='Approvers')

    @api.model
    def _list_all_models(self):
        lang = self.env.lang or 'en_US'
        self.env.cr.execute(
            "SELECT model, COALESCE(name->>%s, name->>'en_US') FROM ir_model ORDER BY 2",
            [lang],
        )
        return self.env.cr.fetchall()

    _sql_constraints = [
        (
            'name_model_unique',
            'unique(name, model_id)',
            'Announcement master already exists for this model.'
        )
    ]

# -*- coding: utf-8 -*-
from dateutil.relativedelta import relativedelta

from odoo import api, fields, models, _
from odoo.exceptions import UserError


class HrOvertimeMonthly(models.Model):
    _name = 'hr.overtime.monthly'
    _description = 'Monthly Overtime List'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'month desc, company_id'

    name = fields.Char(compute='_compute_name', store=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company, index=True)
    month = fields.Date(string='Month', required=True, help="First day of the month.",
                        default=lambda s: fields.Date.today().replace(day=1) - relativedelta(months=1))
    approver_id = fields.Many2one('res.users', string='Approver', tracking=True,
                                  compute='_compute_approver', store=True, readonly=False)
    state = fields.Selection([('draft', 'Draft'), ('sent', 'Sent for Approval'), ('approved', 'Approved'),
                              ('refused', 'Refused')], default='draft', tracking=True)
    line_ids = fields.One2many('hr.overtime.request', 'monthly_id', string='Overtime Entries')
    total_hours = fields.Float(compute='_compute_totals', store=True)
    employee_count = fields.Integer(compute='_compute_totals', store=True)

    _unique_company_month = models.Constraint('unique(company_id, month)', "A monthly OT list already exists for this company and month.")

    @api.depends('company_id', 'month')
    def _compute_name(self):
        for rec in self:
            rec.name = _("OT List %(month)s - %(company)s", month=rec.month and rec.month.strftime('%b %Y') or '',
                         company=rec.company_id.name or '')

    @api.depends('company_id')
    def _compute_approver(self):
        for rec in self:
            rec.approver_id = rec.company_id.hrms_ot_approver_id

    @api.depends('line_ids.hours', 'line_ids.employee_id', 'line_ids.state')
    def _compute_totals(self):
        for rec in self:
            lines = rec.line_ids.filtered(lambda l: l.state != 'refused')
            rec.total_hours = sum(lines.mapped('hours'))
            rec.employee_count = len(lines.employee_id)

    # ------------------------------------------------------------------ actions
    def action_collect(self):
        """Pull every submitted OT entry of the month into this list."""
        for rec in self:
            month_end = rec.month + relativedelta(months=1)
            entries = self.env['hr.overtime.request'].search([
                ('company_id', '=', rec.company_id.id), ('state', '=', 'submitted'),
                ('monthly_id', '=', False), ('date', '>=', rec.month), ('date', '<', month_end)])
            entries.with_context(hrms_ot_internal=True).write({'monthly_id': rec.id})

    def action_send(self):
        for rec in self:
            if not rec.approver_id:
                raise UserError(_("Set the monthly OT approver on the company (or on this list)."))
            rec.action_collect()
            if not rec.line_ids:
                raise UserError(_("There is no submitted overtime for this month."))
            rec.state = 'sent'
            rec.activity_schedule('mail.mail_activity_data_todo', user_id=rec.approver_id.id,
                                  summary=_("Approve overtime list"),
                                  note=_("Please review the overtime list for %s.", rec.month.strftime('%B %Y')))
            template = self.env.ref('paseo_ms_hrms.mail_template_monthly_ot', raise_if_not_found=False)
            if template:
                template.send_mail(rec.id, force_send=False,
                                   email_values={'email_to': rec.approver_id.email_formatted or rec.approver_id.email})

    def _approver_check(self):
        if self.env.user.has_group('hr.group_hr_manager'):
            return
        for rec in self:
            if rec.approver_id != self.env.user:
                raise UserError(_("Only %s can approve this list.", rec.approver_id.name))

    def action_approve(self):
        self._approver_check()
        for rec in self.sudo():
            rec.line_ids.filtered(lambda l: l.state == 'submitted').action_approve_sudo()
            rec.state = 'approved'
            rec.activity_feedback(['mail.mail_activity_data_todo'])

    def action_refuse(self):
        self._approver_check()
        for rec in self.sudo():
            rec.line_ids.filtered(lambda l: l.state == 'submitted')._set(state='refused')
            rec.state = 'refused'
            rec.activity_unlink(['mail.mail_activity_data_todo'])

    def action_reset(self):
        for rec in self:
            approved = rec.line_ids.filtered(lambda l: l.state == 'approved')
            approved._hrms_remove_timesheet()
            approved._set(state='submitted', amount=0.0)
            rec.state = 'draft'

    # ------------------------------------------------------------------ cron: create + send last month's lists
    @api.model
    def _cron_hrms_monthly_ot(self):
        month = fields.Date.today().replace(day=1) - relativedelta(months=1)
        for company in self.env['res.company'].sudo().search([('hrms_ot_approver_id', '!=', False)]):
            sheet = self.search([('company_id', '=', company.id), ('month', '=', month)], limit=1)
            if sheet:
                continue
            sheet = self.create({'company_id': company.id, 'month': month})
            sheet.action_collect()
            if sheet.line_ids:
                sheet.action_send()
            else:
                sheet.unlink()

# -*- coding: utf-8 -*-
from datetime import timedelta

from odoo import api, fields, models, _


class HrEmployeeFlightTicket(models.Model):
    _name = 'hr.employee.flight.ticket'
    _description = 'Employee Flight Ticket'
    _order = 'travel_date desc, id desc'

    employee_id = fields.Many2one('hr.employee', required=True, ondelete='cascade', index=True)
    ticket_type = fields.Selection([('onward', 'Onward'), ('return', 'Return'), ('round', 'Round trip')],
                                   default='onward', required=True)
    airline = fields.Char()
    ticket_no = fields.Char(string='Ticket / PNR No.')
    origin = fields.Char(string='From')
    destination = fields.Char(string='To')
    travel_date = fields.Date()
    return_date = fields.Date()
    attachment_ids = fields.Many2many('ir.attachment', 'hrms_flight_ticket_attachment_rel',
                                      'ticket_id', 'attachment_id', string='Ticket Copy')
    note = fields.Char()


class HrEmployeeExperience(models.Model):
    _name = 'hr.employee.experience'
    _description = 'Employee Previous Experience'
    _order = 'date_from desc, id desc'

    employee_id = fields.Many2one('hr.employee', required=True, ondelete='cascade', index=True)
    employer = fields.Char(required=True)
    designation = fields.Char()
    date_from = fields.Date()
    date_to = fields.Date()
    note = fields.Char()
    attachment_ids = fields.Many2many('ir.attachment', 'hrms_employee_experience_attachment_rel',
                                      'experience_id', 'attachment_id', string='Certificates / Documents')


class HrEmployeeEducation(models.Model):
    _name = 'hr.employee.education'
    _description = 'Employee Education'
    _order = 'year desc, id desc'

    employee_id = fields.Many2one('hr.employee', required=True, ondelete='cascade', index=True)
    qualification = fields.Char(required=True)
    institution = fields.Char()
    year = fields.Char(string='Year of Passing')
    grade = fields.Char(string='Grade / %')
    attachment_ids = fields.Many2many('ir.attachment', 'hrms_employee_education_attachment_rel',
                                      'education_id', 'attachment_id', string='Certificates / Documents')


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    hrms_blood_group = fields.Selection(
        [('a+', 'A+'), ('a-', 'A-'), ('b+', 'B+'), ('b-', 'B-'),
         ('ab+', 'AB+'), ('ab-', 'AB-'), ('o+', 'O+'), ('o-', 'O-')],
        string='Blood Group', groups='hr.group_hr_user', tracking=True)
    hrms_work_permit_no = fields.Char(string='Work Permit No.', groups='hr.group_hr_user', tracking=True)
    hrms_work_permit_expiry = fields.Date(string='Work Permit Expiry', groups='hr.group_hr_user', tracking=True)
    hrms_work_permit_notified = fields.Date(groups='hr.group_hr_user', copy=False,
                                            help="Expiry date for which the alert was already sent.")
    hrms_medical_certificate = fields.Binary(string='Medical Certificate', attachment=True, groups='hr.group_hr_user')
    hrms_medical_certificate_name = fields.Char(groups='hr.group_hr_user')
    hrms_medical_certificate_date = fields.Date(string='Medical Cert. Date', groups='hr.group_hr_user')
    hrms_medical_certificate_expiry = fields.Date(string='Medical Cert. Expiry', groups='hr.group_hr_user', tracking=True)
    hrms_medical_certificate_notified = fields.Date(groups='hr.group_hr_user', copy=False)
    hrms_flight_ticket_ids = fields.One2many('hr.employee.flight.ticket', 'employee_id', string='Flight Tickets',
                                             groups='hr.group_hr_user')
    hrms_experience_ids = fields.One2many('hr.employee.experience', 'employee_id', string='Previous Experience',
                                          groups='hr.group_hr_user')
    hrms_education_ids = fields.One2many('hr.employee.education', 'employee_id', string='Education',
                                         groups='hr.group_hr_user')

    # ------------------------------------------------------------------ working schedule
    @api.model_create_multi
    def create(self, vals_list):
        """New employees get the schedule generated from their own company's shift lines
        (the standard default uses the *active* company, which is wrong in multi-company)."""
        Company = self.env['res.company'].sudo()
        for vals in vals_list:
            if 'resource_calendar_id' in vals:
                continue
            company = Company.browse(vals.get('company_id')) if vals.get('company_id') else self.env.company
            if company.hrms_calendar_id:
                vals['resource_calendar_id'] = company.hrms_calendar_id.id
        return super().create(vals_list)

    @api.onchange('company_id')
    def _onchange_hrms_company_calendar(self):
        calendar = self.company_id.sudo().hrms_calendar_id
        if calendar:
            self.resource_calendar_id = calendar

    # ------------------------------------------------------------------ expiry alerts
    @api.model
    def _cron_hrms_document_expiry(self):
        today = fields.Date.context_today(self)
        template = self.env.ref('paseo_ms_hrms.mail_template_document_expiry', raise_if_not_found=False)
        if not template:
            return
        for company in self.env['res.company'].sudo().search([]):
            days = company.hrms_expiry_notice_days
            if not days:
                continue
            limit = today + timedelta(days=days)
            domain = [('company_id', '=', company.id), ('active', '=', True)]
            employees = self.sudo().search(domain)
            for emp in employees:
                emp._hrms_notify_expiry(template, 'hrms_work_permit_expiry', 'hrms_work_permit_notified',
                                        _('Work Permit'), emp.hrms_work_permit_no, limit, today)
                emp._hrms_notify_expiry(template, 'hrms_medical_certificate_expiry', 'hrms_medical_certificate_notified',
                                        _('Medical Certificate'), '', limit, today)

    def _hrms_notify_expiry(self, template, expiry_field, notified_field, label, ref, limit, today):
        self.ensure_one()
        expiry = self[expiry_field]
        if not expiry or expiry > limit or self[notified_field] == expiry:
            return
        to_email = self.work_email or self.private_email
        if not to_email:
            self.message_post(body=_("%(doc)s expires on %(date)s but the employee has no e-mail address.",
                                     doc=label, date=expiry))
            return
        cc = ','.join(p.email for p in self.company_id.hrms_expiry_cc_partner_ids if p.email)
        template.with_context(hrms_doc_name=label, hrms_doc_ref=ref or '', hrms_expiry=expiry,
                              hrms_days_left=(expiry - today).days).send_mail(
            self.id, force_send=False, email_values={'email_to': to_email, 'email_cc': cc})
        self[notified_field] = expiry

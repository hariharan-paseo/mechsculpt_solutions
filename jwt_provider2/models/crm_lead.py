# -*- coding: utf-8 -*-
from odoo import fields, models
from odoo.tools import formataddr


class CrmLead(models.Model):
    _inherit = 'crm.lead'

    # Employees log in to the mobile app with a PIN and share one Odoo API user,
    # so create_uid is always that user. This field keeps the real person.
    mech_submitted_by_id = fields.Many2one(
        'hr.employee', string='Submitted By (App)', readonly=True, index=True,
        ondelete='set null', copy=False,
        help="Employee who created this opportunity from the mobile app.")

    def _mech_app_employee(self):
        '''Who gets the app notifications of this RFQ: the employee who submitted it,
        else the salesperson (employee) of the opportunity.'''
        self.ensure_one()
        employee = self.mech_submitted_by_id
        if not employee and 'sales_employee_id' in self._fields:
            employee = self.sales_employee_id
        return employee.sudo()

    def _paseo_rfq_creator_email(self):
        '''Submitted from the app: create_uid is the shared API user, the creator is the employee.'''
        self.ensure_one()
        employee = self.sudo().mech_submitted_by_id
        if not employee:
            return super()._paseo_rfq_creator_email()
        email = employee.work_email or employee.user_id.email
        return formataddr((employee.name, email)) if email else False

    def _paseo_rfq_notify(self, event, **values):
        '''paseo_ms_target hook: list the event in the app and push it to the employee's phones.
        Push event rfq_rejected: type, rfq_id, rfq_number, reason, deep_link = app://crm/rfq/{id}.'''
        res = super()._paseo_rfq_notify(event, **values)
        Notification = self.env['mech.mobile.notification'].sudo()
        for lead in self:
            employee = lead._mech_app_employee()
            if not employee:
                continue
            reason = values.get('reason')
            if event == 'rfq_lost':
                reason = lead.lost_reason_id.name or lead.lost_reason_text or ''
            deadline = values.get('deadline')
            Notification._notify(
                employee, event,
                {
                    'rfq_id': lead.id,
                    'rfq_number': lead.rfq_sequence or '',
                    'number': lead.rfq_sequence or lead.name,
                    'reason': reason or '',
                    'deadline': deadline.strftime('%d %b %Y') if deadline else '',   # 15 Dec 2026
                    'by_name': values.get('by_name') or '',
                },
                deep_link='app://crm/rfq/%d' % lead.id,
                res_model='crm.lead', res_id=lead.id,
            )
        return res

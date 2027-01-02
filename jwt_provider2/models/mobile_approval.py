# -*- coding: utf-8 -*-
"""
Approvals in the mobile app (new in 20.0.1.31.0).

An employee gets the Approvals menu with the box "Approvals" on the Mobile App tab, and chooses the
modules under it. The app shows only what is assigned to the employee's Related User in Odoo:

    crm        RFQs waiting for the company's RFQ Approver          (paseo_ms_target)
    overtime   submitted overtime of the company's OT Approver      (paseo_ms_hrms)
    leave      time off requests this user is responsible for
    expense    submitted claims whose Approver is this user

Approve and reject run the same steps as the buttons in Odoo, as that user.
"""
from odoo import _, api, fields, models
from odoo.exceptions import UserError

MODULES = [('crm', 'CRM'), ('overtime', 'Overtime'), ('leave', 'Leave'), ('expense', 'Expense')]
MODEL_NAMES = {'crm': 'crm.lead', 'overtime': 'hr.overtime.request',
               'leave': 'hr.leave', 'expense': 'hr.expense'}


class MechApprovalModule(models.Model):
    _name = 'mech.approval.module'
    _description = 'Mobile App Approval Module'
    _order = 'sequence, id'

    name = fields.Char(required=True, translate=True)
    code = fields.Selection(MODULES, required=True)
    sequence = fields.Integer(default=10)

    _code_uniq = models.Constraint('UNIQUE(code)', "This approval module already exists.")


class MechApproval(models.AbstractModel):
    _name = 'mech.approval'
    _description = 'Mobile App Approvals'

    # ---- who sees what -----------------------------------------------------------
    @api.model
    def _pending_domain(self, module, user):
        companies = [('company_id', 'in', user.company_ids.ids)]
        if module == 'crm':
            return companies + [('active', '=', True), ('rfq_approval_state', '=', 'submitted'),
                                ('rfq_app_stage', '=', 'submitted'),
                                ('company_id.rfq_approver_id', '=', user.id)]
        if module == 'overtime':
            return companies + [('state', '=', 'submitted'),
                                ('company_id.hrms_ot_approver_id', '=', user.id)]
        if module == 'expense':
            return companies + [('state', '=', 'submitted'), ('manager_id', '=', user.id)]
        # leave: candidates only, _pending() keeps the ones this user is responsible for
        return [('state', 'in', ('confirm', 'validate1')),
                ('employee_id.company_id', 'in', user.company_ids.ids),
                '|', '|', ('employee_id.leave_manager_id', '=', user.id),
                ('employee_id.parent_id.user_id', '=', user.id),
                ('employee_id.hr_responsible_id', '=', user.id)]

    @api.model
    def _pending(self, module, user):
        """Requests of ``module`` waiting for ``user``, oldest first (sudo records)."""
        records = self.env[MODEL_NAMES[module]].sudo().search(self._pending_domain(module, user), order='id')
        if module == 'leave':
            records = records.filtered(lambda leave: leave._get_responsible_for_approval() == user)
        return records

    @api.model
    def _crm_domain(self, user, state):
        """RFQs of the companies ``user`` approves for, by approval state (history for approved/rejected)."""
        if state == 'submitted':
            return self._pending_domain('crm', user)
        domain = [('company_id', 'in', user.company_ids.ids), ('company_id.rfq_approver_id', '=', user.id),
                  ('type', '=', 'opportunity'), ('rfq_approval_state', '=', state),
                  '|', ('active', '=', True), ('won_status', '=', 'lost')]
        if state == 'approved':          # only those that went through the approval
            domain.append(('rfq_approved_by_id', '!=', False))
        return domain

    @api.model
    def _pending_counts(self, employee):
        """{code: count} for the modules of the employee ({} when Approvals is off)."""
        employee = employee.sudo()
        codes = employee._mobile_approval_codes()
        user = employee.user_id
        return {code: len(self._pending(code, user)) if user else 0 for code in codes}

    @api.model
    def _is_assigned(self, record, module, user):
        """Was (or is) this request ``user``'s to decide? Tells "already decided" from "not yours"."""
        if module == 'crm':
            return record.company_id.rfq_approver_id == user
        if module == 'overtime':
            return record.company_id.hrms_ot_approver_id == user
        if module == 'expense':
            return record.manager_id == user
        employee = record.employee_id
        return user in (employee.leave_manager_id | employee.parent_id.user_id | employee.hr_responsible_id)

    # ---- decide --------------------------------------------------------------------
    @api.model
    def _as_approver(self, record, user, company):
        """``record`` as the approver, with the request's company active."""
        company_ids = [company.id] + [c for c in user.company_ids.ids if c != company.id]
        return record.with_user(user).with_context(allowed_company_ids=company_ids)

    @api.model
    def _approve(self, record, module, user, approved_hours=None, confirm_duplicate=False):
        """Returns True, or "duplicate" when an expense looks like one already claimed."""
        if module == 'crm':
            # sudo after with_user: the approver needs no Sales rights, env.user stays the approver
            self._as_approver(record, user, record.company_id).sudo().action_rfq_approve()
        elif module == 'overtime':
            overtime = self._as_approver(record, user, record.company_id).sudo()
            if approved_hours:
                overtime.write({'approved_hours': approved_hours})
            overtime.action_approve()
        elif module == 'leave':
            leave = self._as_approver(record, user, record.employee_id.company_id)
            if not (leave.can_approve or leave.can_validate):
                raise UserError(_("You cannot approve this leave."))
            leave.action_approve()
        else:
            expense = self._as_approver(record, user, record.company_id)
            if isinstance(expense.action_approve(), dict):       # Odoo's "duplicate expense" question
                if not confirm_duplicate:
                    return 'duplicate'
                expense._do_approve()
        return True

    @api.model
    def _reject(self, record, module, user, reason):
        if module == 'crm':
            self._as_approver(record, user, record.company_id).sudo()._paseo_rfq_reject(reason)
        elif module == 'overtime':
            overtime = self._as_approver(record, user, record.company_id).sudo()
            overtime.write({'refuse_reason': reason})            # read by the push to the employee
            overtime.action_refuse()
        elif module == 'leave':
            leave = self._as_approver(record, user, record.employee_id.company_id)
            if not leave.can_refuse:
                raise UserError(_("You cannot refuse this leave."))
            leave.action_refuse()
            record.sudo().message_post(body=_("Refused from the mobile app by %(name)s: %(reason)s",
                                              name=user.name, reason=reason))
        else:
            expense = self._as_approver(record, user, record.company_id)
            expense._check_can_refuse()
            expense._do_refuse(reason)

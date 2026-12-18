# -*- coding: utf-8 -*-
import logging

from odoo import _, models
from odoo.tools import format_date

from .mail_util import send_approval_mail

_logger = logging.getLogger(__name__)


class HrLeave(models.Model):
    _inherit = 'hr.leave'

    def _process_auto_approve_activities(self):
        '''
        Leave requests from the mobile app are created by the shared API user, who is a time off
        officer. Odoo approves at once a request an officer creates for someone else, so without
        this an app request would skip the approver.

        With the context key ``mech_mobile_leave`` the request is handled as if the employee had
        created it: it waits for the approver of its time type (only types with no validation are
        approved at once).
        '''
        if not self.env.context.get('mech_mobile_leave') or self.validation_type == 'no_validation':
            return super()._process_auto_approve_activities()
        self.ensure_one()
        holiday_sudo = self.sudo()
        holiday_sudo.add_follower(self.employee_id.id)
        if self.validation_type == 'manager':
            holiday_sudo.message_subscribe(partner_ids=self.employee_id.leave_manager_id.partner_id.ids)
        holiday_sudo.activity_update()

    # ---- e-mail to the approver -------------------------------------------------------
    def _notify_leave_request(self):
        '''
        Odoo notifies the approver when a request is waiting. Approvers who get notifications
        by e-mail already receive a mail; those set to "Handle in Odoo" get one here, so every
        approver is e-mailed exactly once.
        '''
        res = super()._notify_leave_request()
        if self.env.context.get('mail_activity_automation_skip'):
            return res
        for leave in self.sudo():
            if leave.work_entry_type_id.leave_validation_type == 'no_validation':
                continue
            approver = leave._get_responsible_for_approval()
            if not approver:
                _logger.warning("Leave %s: no approver found for %s", leave.id, leave.employee_id.name)
                continue
            for user in approver.filtered(lambda u: u.notification_type != 'email' and u.email):
                send_approval_mail(
                    leave, user,
                    _("Leave request of %s", leave.employee_id.name),
                    _("A leave request is waiting for your approval."),
                    [(_("Employee"), leave.employee_id.name),
                     (_("Leave Type"), leave.work_entry_type_id.name),
                     (_("Period"), leave._mech_period()),
                     (_("Duration"), leave.duration_display),
                     (_("Reason"), leave.private_name)])
        return res

    # ---- push to the employee ---------------------------------------------------------
    def _mech_period(self):
        self.ensure_one()
        first, last = self.request_date_from, self.request_date_to or self.request_date_from
        if first == last:
            return format_date(self.env, first)
        return '%s - %s' % (format_date(self.env, first), format_date(self.env, last))

    def write(self, vals):
        before = {leave.id: leave.state for leave in self} if 'state' in vals else {}
        res = super().write(vals)
        if before:
            for leave in self.sudo():
                if leave.state not in ('validate', 'refuse') or before[leave.id] == leave.state \
                        or leave.validation_type == 'no_validation':
                    continue
                self.env['mech.mobile.notification'].sudo()._notify(
                    leave.employee_id,
                    'leave_approved' if leave.state == 'validate' else 'leave_rejected',
                    {
                        'leave_id': leave.id,
                        'leave_type': leave.work_entry_type_id.name,
                        'period': leave._mech_period(),
                    },
                    deep_link='app://leave/%d' % leave.id,
                    res_model=leave._name, res_id=leave.id,
                )
        return res

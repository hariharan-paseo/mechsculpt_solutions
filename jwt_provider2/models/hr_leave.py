# -*- coding: utf-8 -*-
from odoo import models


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

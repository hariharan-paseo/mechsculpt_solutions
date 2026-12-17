# -*- coding: utf-8 -*-
"""Change the mobile app password of employees, like Odoo's "Change Password" for users."""
from odoo import _, fields, models
from odoo.addons.base.models.res_users import check_identity
from odoo.exceptions import UserError


class MechMobilePasswordWizard(models.TransientModel):
    _name = 'mech.mobile.password.wizard'
    _description = 'Change Mobile App Password'
    _transient_max_hours = 0.2

    line_ids = fields.One2many('mech.mobile.password.line', 'wizard_id', string='Employees')

    @check_identity
    def action_change_password(self):
        """Asks for the HR user's own password first, as Odoo does."""
        self.ensure_one()
        lines = self.line_ids.filtered('new_passwd')
        if not lines:
            raise UserError(_("Enter the new password."))
        lines.employee_id.check_access('write')
        for line in lines:
            line.employee_id._mobile_set_password(line.new_passwd)
        # whoever used the old password has to sign in again
        lines.employee_id._mobile_revoke_tokens()
        # don't keep the typed passwords in the database longer than necessary
        self.line_ids.write({'new_passwd': False})
        return {'type': 'ir.actions.act_window_close'}


class MechMobilePasswordLine(models.TransientModel):
    _name = 'mech.mobile.password.line'
    _description = 'Change Mobile App Password: employee'
    _transient_max_hours = 0.2

    wizard_id = fields.Many2one('mech.mobile.password.wizard', required=True, ondelete='cascade')
    employee_id = fields.Many2one('hr.employee', string='Employee', required=True, ondelete='cascade')
    work_email = fields.Char(related='employee_id.work_email', string='Login Email')
    new_passwd = fields.Char(string='New Password')

# -*- coding: utf-8 -*-
"""
"Send App Login Details" (new in 20.0.1.17.0).

Employee form header button. Nothing is generated or changed: the e-mail carries the employee's
existing PIN and the existing mobile app password.

Odoo keeps only a hash of the app password, so it can't be read back. The button therefore opens a
small window where HR types the employee's current app password. It is checked against the saved
hash: a wrong one is refused, so the e-mail can never carry a password that does not work. Then the
template "Mobile App: login details" (data/mobile_credentials_mail.xml) is sent:
    From the company e-mail, To the employee's work e-mail, Cc the HR address (mech.hr_contact_email).
The typed password is not saved (the window is cleared) and the sent mail is deleted afterwards.
The employee stays signed in, the PIN and the password stay as they are.

The store buttons use the newest published release of each platform in Employees > Configuration >
Mobile App Versions (highest version, then build number, with a Store URL).
"""
from odoo import _, fields, models
from odoo.exceptions import AccessError, UserError

HR_EMAIL_PARAM = 'mech.hr_contact_email'


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    def action_send_mobile_app_password(self):
        """Header button: opens the window that asks for the current app password."""
        if not self.env.user.has_group('hr.group_hr_user'):
            raise AccessError(_("Only HR users can send the mobile app login details."))
        self.ensure_one()
        self.check_access('write')
        wizard = self.env['mech.mobile.login.wizard'].create({'employee_id': self.id})
        return {
            'type': 'ir.actions.act_window',
            'name': _("Send App Login Details"),
            'res_model': wizard._name,
            'res_id': wizard.id,
            'view_mode': 'form',
            'target': 'new',
        }


class MechMobileLoginWizard(models.TransientModel):
    _name = 'mech.mobile.login.wizard'
    _description = 'Send App Login Details'
    _transient_max_hours = 0.2

    employee_id = fields.Many2one('hr.employee', required=True, readonly=True, ondelete='cascade')
    work_email = fields.Char(related='employee_id.work_email', string='Send To')
    pin = fields.Char(related='employee_id.pin', string='PIN')

    def action_send(self):
        self.ensure_one()
        if not self.env.user.has_group('hr.group_hr_user'):
            raise AccessError(_("Only HR users can send the mobile app login details."))
        employee = self.employee_id.sudo()
        self.employee_id.check_access('write')
        if not employee.work_email:
            raise UserError(_("%s has no work email.", employee.name))
        if not employee.company_id.email:
            raise UserError(_("The company %s has no email address (it is the sender).",
                              employee.company_id.name))
        if not employee.pin:
            raise UserError(_("%s has no PIN (HR Settings tab).", employee.name))
        password = employee.mobile_password_plain
        if not employee.mobile_password_hash:
            raise UserError(_("%s has no mobile app password yet. Set one with Change Password "
                              "(Mobile App tab) first.", employee.name))
        # The readable copy is only filled when a password is set through Change Password. Passwords
        # saved before that existed have a hash only, and the hash cannot be turned back into text.
        if not password or not employee._mobile_check_password(password):
            raise UserError(_("The saved mobile app password of %s is not available in readable form. "
                              "Set it once with Change Password (Mobile App tab), then send again.",
                              employee.name))

        params = self.env['ir.config_parameter'].sudo()
        Version = self.env['mech.app.version']
        template = self.env.ref('jwt_provider2.mail_template_mobile_app_login').sudo()
        template.with_context(
            mobile_app_password=password,
            mobile_hr_email=(params.get_str(HR_EMAIL_PARAM) or '').strip(),
            mobile_base_url=(params.get_str('web.base.url') or '').rstrip('/'),
            mobile_store_url_ios=Version._latest_store_url('ios'),
            mobile_store_url_android=Version._latest_store_url('android'),
        ).send_mail(employee.id, force_send=True, raise_exception=True, email_values={'auto_delete': True})

        self.employee_id.message_post(body=_("Mobile app login details sent to %s.", employee.work_email))
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {'type': 'success', 'message': _("Login details sent to %s.", employee.work_email),
                       'next': {'type': 'ir.actions.act_window_close'}},
        }

# -*- coding: utf-8 -*-
"""
"Send App Login Details" (new in 20.0.1.17.0).

Employee form > Mobile App tab (and Actions in the employee list). For each employee it
    1. makes a new random mobile app password,
    2. e-mails the template "Mobile App: login details" (data/mobile_credentials_mail.xml):
       from the company e-mail, to the employee's work e-mail, Cc the HR address
       (system parameter mech.hr_contact_email),
    3. saves the password (only its hash is stored) and signs the employee out of the app.

The e-mail is sent first and right away, so if the mail server refuses it nothing changes: the old
password keeps working. The password exists only in this e-mail (the mail record is deleted after
sending), it can't be read back from Odoo. Pressing the button again makes a new one.

The e-mail shows the store buttons of the newest published build of each platform in
Employees > Configuration > Mobile App Versions (highest version, then build number, with a Store URL).
"""
import secrets

from odoo import _, api, models
from odoo.exceptions import AccessError, UserError

HR_EMAIL_PARAM = 'mech.hr_contact_email'
PASSWORD_LENGTH = 10
# no look-alikes (0 O 1 l I), easy to type on a phone
PASSWORD_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789'


def generate_mobile_password(length=PASSWORD_LENGTH):
    while True:
        password = ''.join(secrets.choice(PASSWORD_ALPHABET) for _i in range(length))
        if (any(c.isupper() for c in password) and any(c.islower() for c in password)
                and any(c.isdigit() for c in password)):
            return password


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    def action_send_mobile_app_password(self):
        if not self.env.user.has_group('hr.group_hr_user'):
            raise AccessError(_("Only HR users can send the mobile app login details."))
        self.check_access('write')
        employees = self.sudo()

        problems = []
        for employee in employees:
            if not employee.work_email:
                problems.append(_("%s has no work email.", employee.name))
            if not employee.company_id.email:
                problems.append(_("The company %s has no email address (it is the sender).",
                                  employee.company_id.name))
        if problems:
            raise UserError('\n'.join(dict.fromkeys(problems)))

        template = self.env.ref('jwt_provider2.mail_template_mobile_app_login').sudo()
        params = self.env['ir.config_parameter'].sudo()
        Version = self.env['mech.app.version']
        context = {
            'mobile_hr_email': (params.get_str(HR_EMAIL_PARAM) or '').strip(),
            'mobile_base_url': (params.get_str('web.base.url') or '').rstrip('/'),
            'mobile_store_url_ios': Version._latest_store_url('ios'),
            'mobile_store_url_android': Version._latest_store_url('android'),
        }
        for employee in employees:
            password = generate_mobile_password()
            # sent now; an error here stops everything and nothing is changed
            template.with_context(mobile_app_password=password, **context).send_mail(
                employee.id, force_send=True, raise_exception=True, email_values={'auto_delete': True})
            employee._mobile_set_password(password)
            employee._mobile_revoke_tokens()
            self.browse(employee.id).message_post(body=_(
                "Mobile app login details sent to %(email)s (a new password was generated).",
                email=employee.work_email))
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'success',
                'message': _("Login details sent to %s.", ', '.join(employees.mapped('name'))),
            },
        }

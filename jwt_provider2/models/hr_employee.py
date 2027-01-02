# -*- coding: utf-8 -*-
import base64
import hashlib
import hmac
import secrets

from odoo import _,fields, api, Command, models
from odoo.exceptions import ValidationError

MOBILE_PASSWORD_MIN_LENGTH = 8

_HASH_ALGO = 'pbkdf2_sha256'
_HASH_ITERATIONS = 260000


def _hash_password(password, salt=None, iterations=_HASH_ITERATIONS):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), iterations)
    return '%s$%d$%s$%s' % (_HASH_ALGO, iterations, salt, base64.b64encode(digest).decode())


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    # Uses Odoo's standard hr.employee "pin" field (Employee form > HR Settings tab).
    # The mobile app logs employees in with company + PIN, so a PIN must point
    # to exactly one active employee inside a company.

    # ---- Mobile app email login --------------------------------------------
    # Employees have no Odoo user, so the app password lives on the employee.
    # A salted PBKDF2 hash is what the login checks (plus a readable copy for the login email). HR sets it with "Change Password" on the "Mobile App" tab.
    mobile_password_hash = fields.Char(
        string='Mobile App Password Hash', copy=False, groups='hr.group_hr_user')
    # Readable copy, kept ONLY so HR can email the login details. Filled by _mobile_set_password.
    # It is not shown on any view; the hash above is what the app login checks.
    mobile_password_plain = fields.Char(
        string='Mobile App Password (readable copy)', copy=False, groups='hr.group_hr_user')
    mobile_password_set = fields.Boolean(
        string='Mobile App Password Set', compute='_compute_mobile_password_set',
        groups='hr.group_hr_user')

    # ---- Mobile app preferences (My Profile screen) - new in 20.0.1.7.0 ------------------
    mobile_notifications_enabled = fields.Boolean(
        groups='hr.group_hr_user', string='App Notifications', default=True,
        help="Set by the employee in the app (My Profile > Notifications).")
    mobile_lang = fields.Char(
        groups='hr.group_hr_user', string='App Language',
        help="Language code picked in the app (My Profile > Language), e.g. en_US or ta_IN.")

    # ---- Admin screens of the app (Admin > Team attendance) - new in 20.0.1.8.0 ------
    mobile_is_admin = fields.Boolean(
        string='App Admin', groups='hr.group_hr_user',
        help="Can open the admin screens of the mobile app (Team attendance) for the employees "
             "of this company. Employees whose user is an Attendance Officer / Administrator "
             "can open them too.")
    mobile_device_ids = fields.One2many('mech.mobile.device', 'employee_id', string='App Devices',
                                        groups='hr.group_hr_user')

    # ---- Mobile app menu privileges (Employee > Mobile App tab) - new in 20.0.1.22.0 ----
    # Which tiles / menus the app shows for this employee.
    # Read by GET /api/mech/menu-privileges.
    mobile_menu_crm = fields.Boolean(
        groups='hr.group_hr_user', string='CRM', compute='_compute_mobile_menu_crm', store=True, readonly=False,
        precompute=True,
        help="Follows 'Is Salesperson' on the employee; HR can still switch it by hand.")
    mobile_menu_leave = fields.Boolean(groups='hr.group_hr_user', string='Leave Menu', default=False)
    mobile_menu_expense = fields.Boolean(groups='hr.group_hr_user', string='Expense', default=False)
    mobile_menu_overtime = fields.Boolean(groups='hr.group_hr_user', string='Overtime', default=False)
    mobile_menu_payslip = fields.Boolean(groups='hr.group_hr_user', string='Payslip', default=False)
    mobile_menu_attendance = fields.Boolean(groups='hr.group_hr_user', string='My Attendances', default=True)
    mobile_menu_notices = fields.Boolean(groups='hr.group_hr_user', string='Notices', default=True)

    # Approvals menu (20.0.1.31.0), see models/mobile_approval.py
    mobile_menu_approvals = fields.Boolean(
        groups='hr.group_hr_user', string='Approvals', default=False,
        help="Shows the Approvals menu in the app. The employee needs a Related User, and sees only "
             "the requests that user has to approve in Odoo.")
    mobile_approval_module_ids = fields.Many2many(
        'mech.approval.module', 'hr_employee_mech_approval_rel', 'employee_id', 'module_id',
        groups='hr.group_hr_user', string='Approval Modules')

    def _mobile_approval_codes(self):
        """Approval modules switched on for the employee, in menu order."""
        self.ensure_one()
        employee = self.sudo()
        if not employee.mobile_menu_approvals:
            return []
        return employee.mobile_approval_module_ids.sorted(lambda m: (m.sequence, m.id)).mapped('code')

    @api.depends('is_crm_salesperson')
    def _compute_mobile_menu_crm(self):
        for employee in self:
            employee.mobile_menu_crm = bool(employee.is_crm_salesperson)

    def _mobile_menu_privileges(self):
        """Menu booleans sent to the app (same keys as GET /api/mech/menu-privileges)."""
        self.ensure_one()
        employee = self.sudo()
        return {
            'crm': employee.mobile_menu_crm,
            'leave': employee.mobile_menu_leave,
            'expense': employee.mobile_menu_expense,
            'overtime': employee.mobile_menu_overtime,
            'payslip': employee.mobile_menu_payslip,
            'my_attendances': employee.mobile_menu_attendance,
            'notices': employee.mobile_menu_notices,
            'approvals': bool(employee._mobile_approval_codes()),
            'approval_modules': employee._mobile_approval_codes(),
        }

    @api.depends('mobile_password_hash')
    def _compute_mobile_password_set(self):
        for employee in self:
            employee.mobile_password_set = bool(employee.sudo().mobile_password_hash)

    def action_mobile_change_password(self):
        """Button on the employee and entry in the list's Actions menu."""
        self.check_access('write')
        wizard = self.env['mech.mobile.password.wizard'].create({
            'line_ids': [Command.create({'employee_id': employee.id}) for employee in self],
        })
        return {
            'type': 'ir.actions.act_window',
            'name': _("Change Mobile App Password"),
            'res_model': wizard._name,
            'res_id': wizard.id,
            'view_mode': 'form',
            'target': 'new',
        }

    def _mobile_set_password(self, password):
        if not password or len(password) < MOBILE_PASSWORD_MIN_LENGTH:
            raise ValidationError(_("The mobile app password must have at least %s characters.",
                                    MOBILE_PASSWORD_MIN_LENGTH))
        self.sudo().write({'mobile_password_hash': _hash_password(password),
                           'mobile_password_plain': password})

    def _mobile_check_password(self, password):
        self.ensure_one()
        stored = self.sudo().mobile_password_hash
        if not stored or not password:
            return False
        try:
            algo, iterations, salt, _digest = stored.split('$', 3)
            if algo != _HASH_ALGO:
                return False
            expected = _hash_password(password, salt, int(iterations))
        except ValueError:
            return False
        return hmac.compare_digest(expected, stored)

    def write(self, vals):
        pin_changed = self.browse()
        if 'pin' in vals:
            pin_changed = self.filtered(lambda e: (e.sudo().pin or False) != (vals['pin'] or False))
        archived = self.filtered('active') if vals.get('active') is False else self.browse()
        res = super().write(vals)
        if archived:
            archived._mobile_revoke_tokens()
        if pin_changed - archived:
            # mech_keep_token: the session that changed its own PIN in the app stays signed in
            (pin_changed - archived)._mobile_revoke_tokens(keep_token=self.env.context.get('mech_keep_token'))
        return res

    def _mobile_revoke_tokens(self, keep_token=None):
        '''Log the employee out of the mobile app (all devices, except keep_token).'''
        domain = [('employee_id', 'in', self.ids)]
        if keep_token:
            domain.append(('token', '!=', keep_token))
        Token = self.env['jwt_provider.access_token'].sudo()
        Token.search(domain).unlink()
        # push tokens that are not tied to the kept session go too
        kept = Token.search([('token', '=', keep_token)]) if keep_token else Token
        device_domain = [('employee_id', 'in', self.ids)]
        if kept:
            device_domain.append(('session_id', '!=', kept.id))
        self.env['mech.mobile.device'].sudo().with_context(active_test=False).search(device_domain).unlink()

    @api.constrains('pin', 'company_id', 'active')
    def _check_mobile_pin(self):
        for employee in self.filtered(lambda e: e.pin and e.active):
            if not employee.pin.isdigit():
                raise ValidationError(_("The PIN of %s must contain digits only.", employee.name))
            duplicate = self.sudo().search([
                ('id', '!=', employee.id),
                ('company_id', '=', employee.company_id.id),
                ('pin', '=', employee.pin),
            ], limit=1)
            if duplicate:
                raise ValidationError(_(
                    "The PIN of %(employee)s is already used by %(other)s in %(company)s. "
                    "Each employee needs a unique PIN to log in to the mobile app.",
                    employee=employee.name, other=duplicate.name,
                    company=employee.company_id.name))



class HrAttendance(models.Model):
    _inherit = 'hr.attendance'

    job_id = fields.Many2one(
        'account.analytic.account',
        string='Job Order',
        index=True,
        ondelete='set null',
    )

    check_in_type = fields.Selection(
        selection=[
            ('customer_site', 'Customer Site'),
            ('office', 'Office'),
            ('home', 'Home'),
        ],
        string='Check-in Type',
        required=True,
        default='office',
    )

    @api.model
    def _cron_auto_check_out(self):
        """Automatic check-out is switched off: an attendance is closed only by the
        employee (or by HR), never after the scheduled hours by Odoo's scheduled action.
        This replaces hr_attendance's method, whatever the company settings say."""
        return



class HrExpense(models.Model):
    _inherit = 'hr.expense'

    job_id = fields.Many2one(
        'account.analytic.account',
        string='Job Order',
        index='btree_not_null',
        check_company=True,
        tracking=True,
        help='Job order this expense was spent on.',
    )

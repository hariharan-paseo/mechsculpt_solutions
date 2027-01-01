# -*- coding: utf-8 -*-
from odoo import fields, models

from .mobile_content_defaults import (DEFAULT_ACCOUNT_DELETION, DEFAULT_OT_RULES,
                                      DEFAULT_PRIVACY_POLICY, DEFAULT_TERMS_OF_USE)

# field -> the "last updated" field the API returns for it
_MOBILE_CONTENT_STAMPS = {
    'mobile_privacy_policy': 'mobile_privacy_policy_updated_on',
    'mobile_ot_rules': 'mobile_privacy_policy_updated_on',
    'mobile_account_deletion': 'mobile_account_deletion_updated_on',
    'mobile_terms_of_use': 'mobile_terms_of_use_updated_on',
}


class ResCompany(models.Model):
    _inherit = 'res.company'

    code = fields.Char(string='Company Code', copy=False,
                       help="Short code of the company, returned by the mobile companies API.")

    mobile_request_project_id = fields.Many2one(
        'project.project', string='Permission / Break Project',
        domain="[('allow_timesheets', '=', True), ('company_id', 'in', [id, False])]",
        help="Timesheets of approved permission and break requests from the mobile app are "
             "logged on this project, unless the employee picked a job in the app.")

    # ---- Mobile app pages (Settings > General Settings > Mobile App) -------------
    # Existing companies get the default text when the module is upgraded.
    mobile_privacy_policy = fields.Html(
        string='Privacy Policy', default=DEFAULT_PRIVACY_POLICY,
        help="Shown in the mobile app. {company_name} is replaced by the company name.")
    mobile_ot_rules = fields.Html(
        string='Overtime (OT) Rules', default=DEFAULT_OT_RULES,
        help="OT rules from the employment contract, shown with the privacy policy. "
             "{company_name} is replaced by the company name.")
    mobile_privacy_policy_updated_on = fields.Datetime(
        string='Privacy Policy Updated On', readonly=True, default=fields.Datetime.now)
    mobile_account_deletion = fields.Html(
        string='Account Deletion Instructions', default=DEFAULT_ACCOUNT_DELETION,
        help="Shown in the mobile app and on the public account deletion page.")
    mobile_account_deletion_updated_on = fields.Datetime(
        string='Account Deletion Updated On', readonly=True, default=fields.Datetime.now)

    mobile_terms_of_use = fields.Html(
        string='Terms of Use', default=DEFAULT_TERMS_OF_USE,
        help="Shown in the mobile app (My Profile > Terms of use). {company_name} is replaced by the company name.")
    mobile_terms_of_use_updated_on = fields.Datetime(
        string='Terms of Use Updated On', readonly=True, default=fields.Datetime.now)

    mobile_attendance_grace_minutes = fields.Integer(
        string='Attendance Grace (Minutes)', default=0,
        help="Check-ins up to this many minutes after the shift start are not late. Also used for "
             "early check-outs and for hours short of the schedule.")

    def write(self, vals):
        # Settings > Save writes every field again: stamp only real changes
        stamps = {
            stamp for name, stamp in _MOBILE_CONTENT_STAMPS.items()
            if name in vals and any(str(company[name] or '') != str(vals[name] or '') for company in self)
        }
        if stamps:
            vals = dict(vals, **{stamp: fields.Datetime.now() for stamp in stamps})
        return super().write(vals)

    def action_mobile_reset_privacy_policy(self):
        self.write({'mobile_privacy_policy': DEFAULT_PRIVACY_POLICY, 'mobile_ot_rules': DEFAULT_OT_RULES})

    def action_mobile_reset_account_deletion(self):
        self.write({'mobile_account_deletion': DEFAULT_ACCOUNT_DELETION})

    def action_mobile_reset_terms_of_use(self):
        self.write({'mobile_terms_of_use': DEFAULT_TERMS_OF_USE})

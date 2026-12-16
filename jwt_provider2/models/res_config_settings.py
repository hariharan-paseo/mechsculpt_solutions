# -*- coding: utf-8 -*-
from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    mobile_api_user_id = fields.Many2one(
        'res.users', string='App API User', config_parameter='jwt_provider2.api_user_id',
        domain=[('share', '=', False)])
    mobile_crm_visibility = fields.Selection(
        [('own', "The employee's own RFQs"), ('company', "All RFQs of the employee's company")],
        string='RFQs Visible in the App', default='own',
        config_parameter='jwt_provider2.crm_visibility')
    mobile_request_project_id = fields.Many2one(
        related='company_id.mobile_request_project_id', readonly=False)

    mobile_privacy_policy = fields.Html(related='company_id.mobile_privacy_policy', readonly=False)
    mobile_ot_rules = fields.Html(related='company_id.mobile_ot_rules', readonly=False)
    mobile_privacy_policy_updated_on = fields.Datetime(related='company_id.mobile_privacy_policy_updated_on')
    mobile_account_deletion = fields.Html(related='company_id.mobile_account_deletion', readonly=False)
    mobile_account_deletion_updated_on = fields.Datetime(related='company_id.mobile_account_deletion_updated_on')

    mobile_terms_of_use = fields.Html(related='company_id.mobile_terms_of_use', readonly=False)
    mobile_terms_of_use_updated_on = fields.Datetime(related='company_id.mobile_terms_of_use_updated_on')

    mobile_attendance_grace_minutes = fields.Integer(related='company_id.mobile_attendance_grace_minutes',
                                                     readonly=False)

    # Push notifications (Firebase Cloud Messaging, HTTP v1) - new in 20.0.1.8.0
    mobile_fcm_service_account = fields.Char(
        string='Firebase Service Account (JSON)',
        config_parameter='jwt_provider2.fcm_service_account',
        groups='base.group_system',
        help="Paste the service-account JSON from Firebase console > Project settings > "
             "Service accounts > Generate new private key.")

    def action_mobile_reset_privacy_policy(self):
        self.company_id.action_mobile_reset_privacy_policy()
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def action_mobile_reset_account_deletion(self):
        self.company_id.action_mobile_reset_account_deletion()
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def action_mobile_reset_terms_of_use(self):
        self.company_id.action_mobile_reset_terms_of_use()
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def action_open_mobile_app_versions(self):
        return self.env['ir.actions.act_window']._for_xml_id('jwt_provider2.action_mech_app_version')

# -*- coding: utf-8 -*-
from odoo import _, fields, models
from odoo.exceptions import AccessError

from .push_sound import platform_blocks, sound_settings


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    mobile_api_user_id = fields.Many2one(
        'res.users', string='App API User', config_parameter='jwt_provider2.api_user_id',
        domain=[('share', '=', False)])
    mobile_crm_visibility = fields.Selection(
        [('own', "The employee's own RFQs"), ('company', "All RFQs of the employee's company")],
        string='RFQs Visible in the App', default='own',
        config_parameter='jwt_provider2.crm_visibility')
    mobile_payslip_code_required = fields.Boolean(
        string='Payslip Download Needs a Code', config_parameter='jwt_provider2.payslip_code_required')
    mobile_claim_code = fields.Char(related='company_id.mobile_claim_code', readonly=False)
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

    # Push notifications (Firebase Cloud Messaging) - the key itself is never shown, see fcm.py
    mobile_fcm_enabled = fields.Boolean(string='Send Push Notifications', config_parameter='mech.fcm_enabled')
    mobile_fcm_key_set = fields.Boolean(compute='_compute_mobile_fcm_key')
    mobile_fcm_project = fields.Char(string='Firebase Project', compute='_compute_mobile_fcm_key')
    mobile_fcm_account = fields.Char(string='Service Account', compute='_compute_mobile_fcm_key')

    def _compute_mobile_fcm_key(self):
        key = self.env['mech.fcm.credential']._mech_current()
        for settings in self:
            settings.mobile_fcm_key_set = bool(key)
            settings.mobile_fcm_project = key.project_id
            settings.mobile_fcm_account = key.client_email

    def action_mobile_fcm_upload(self):
        return {'type': 'ir.actions.act_window', 'name': _("Upload Firebase Key File"),
                'res_model': 'mech.fcm.key.wizard', 'view_mode': 'form', 'target': 'new'}

    def action_mobile_fcm_remove(self):
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(_("Only administrators can remove the Firebase key."))
        self.env['mech.fcm.credential'].sudo().search([]).unlink()
        return {'type': 'ir.actions.client', 'tag': 'reload'}

    def action_mobile_fcm_test(self):
        """Sign in to Google and let FCM validate a message without delivering it."""
        account = self.env['mech.fcm.credential']._mech_send_one(
            {'topic': 'odoo-setup-test',
             'notification': {'title': "Setup test", 'body': "Odoo can reach FCM"},
             # FCM also checks the sound fields (a wrong field name fails here, not on the phone)
             **platform_blocks('other', sound_settings(self.env['ir.config_parameter'].sudo()))},
            validate_only=True)
        return {'type': 'ir.actions.client', 'tag': 'display_notification',
                'params': {'type': 'success', 'title': _("Connection OK"),
                           'message': _("Signed in as %s. FCM accepted the test message.", account)}}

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

# -*- coding: utf-8 -*-
"""
Firebase Cloud Messaging (HTTP v1): where the key lives and how Odoo talks to Google.

Odoo.sh gives no safe place for a key file on the server, so the service-account JSON is kept
in the database, in mech.fcm.credential. That model has NO access rule on purpose: no user,
administrators included, can read it from the screens or the API. Only this code reads it
(superuser). It is still part of database backups, so use a service account that can only
send messages. data/neutralize.sql removes the key from Odoo.sh staging / development copies.

System parameters (names from the mobile team's setup guide):
    mech.fcm_enabled      master switch, False stops all pushes at once
    mech.fcm_project_id   used in the FCM URL, filled from the uploaded key
"""
import json
import logging
import time

import jwt
import requests

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

_logger = logging.getLogger(__name__)

FCM_ENABLED_PARAM = 'mech.fcm_enabled'
FCM_PROJECT_PARAM = 'mech.fcm_project_id'
FCM_SCOPE = 'https://www.googleapis.com/auth/firebase.messaging'
FCM_SEND_URL = 'https://fcm.googleapis.com/v1/projects/%s/messages:send'
GOOGLE_TOKEN_URI = 'https://oauth2.googleapis.com/token'
HTTP_TIMEOUT = 10
_access_tokens = {}         # (client_email, private_key_id) -> (access_token, expires_at)

# error text from Google -> what to do about it
HINTS = (
    ('account not found', "The key or the service account was deleted. Create a new key and upload it."),
    ('Invalid JWT Signature', "The key was revoked. Create a new key and upload it."),
    ('invalid_grant', "Google rejected the sign-in. Check the server clock, or create a new key and upload it."),
    ('has not been used', "Enable the Firebase Cloud Messaging API (V1) in Google Cloud."),
    ('SERVICE_DISABLED', "Enable the Firebase Cloud Messaging API (V1) in Google Cloud."),
    ('cloudmessaging.messages.create', "Give the service account the role Firebase Cloud Messaging API Admin."),
    ('SENDER_ID_MISMATCH', "The phone belongs to another Firebase project. Check the project ID and the app build."),
    ('THIRD_PARTY_AUTH_ERROR', "The APNs key is missing or wrong in Firebase (iPhone only)."),
    ('UNREGISTERED', "The app was removed or its token changed. Open the app again to register the phone."),
)


def error_hint(text):
    return next((hint for key, hint in HINTS if key.lower() in (text or '').lower()), '')


class FcmError(Exception):
    pass


class MechFcmCredential(models.Model):
    _name = 'mech.fcm.credential'
    _description = 'Firebase service account (push notifications)'

    key_json = fields.Text(required=True)
    client_email = fields.Char()
    project_id = fields.Char()
    private_key_id = fields.Char()

    @api.model
    def _mech_current(self):
        return self.sudo().search([], order='id desc', limit=1)

    @api.model
    def _mech_info(self):
        """The service account as a dict, or None when no key was uploaded."""
        record = self._mech_current()
        return json.loads(record.key_json) if record else None

    @api.model
    def _mech_store(self, content):
        """Check the uploaded file and keep it (replaces the previous key)."""
        try:
            info = json.loads(content.decode('utf-8-sig'))
            if not isinstance(info, dict) or info.get('type') != 'service_account':
                raise ValueError
        except ValueError:
            raise UserError(_("This is not a service-account key file. Upload the JSON file downloaded from "
                              "Google Cloud or Firebase (not google-services.json)."))
        missing = [k for k in ('client_email', 'private_key', 'project_id') if not info.get(k)]
        if missing:
            raise UserError(_("The key file has no %s.", ', '.join(missing)))
        try:
            jwt.encode({'check': True}, info['private_key'], algorithm='RS256')
        except Exception:
            raise UserError(_("The private key in this file can't be read."))
        self.sudo().search([]).unlink()
        record = self.sudo().create({
            'key_json': json.dumps(info),
            'client_email': info['client_email'],
            'project_id': info['project_id'],
            'private_key_id': info.get('private_key_id'),
        })
        self.env['ir.config_parameter'].sudo().set_str(FCM_PROJECT_PARAM, info['project_id'])
        _access_tokens.clear()
        _logger.info("Firebase key uploaded for %s by %s (uid %s)", info['client_email'],
                     self.env.user.login, self.env.uid)
        return record

    # -- talking to Google --------------------------------------------------------------
    @api.model
    def _mech_is_enabled(self):
        return self.env['ir.config_parameter'].sudo().get_bool(FCM_ENABLED_PARAM, True)

    @api.model
    def _mech_project_id(self, info):
        return self.env['ir.config_parameter'].sudo().get_str(FCM_PROJECT_PARAM).strip() or info['project_id']

    @api.model
    def _mech_access_token(self, info):
        """OAuth token for FCM, cached by each worker until shortly before it expires."""
        cache_key = (info['client_email'], info.get('private_key_id'))
        cached = _access_tokens.get(cache_key)
        now = int(time.time())
        if cached and cached[1] > now + 60:
            return cached[0]
        # always Google's address, never the token_uri written in the uploaded file
        assertion = jwt.encode({
            'iss': info['client_email'],
            'scope': FCM_SCOPE,
            'aud': GOOGLE_TOKEN_URI,
            'iat': now,
            'exp': now + 3600,
        }, info['private_key'], algorithm='RS256')
        response = requests.post(GOOGLE_TOKEN_URI, data={
            'grant_type': 'urn:ietf:params:oauth:grant-type:jwt-bearer',
            'assertion': assertion,
        }, timeout=HTTP_TIMEOUT)
        if not response.ok:
            raise FcmError("Google sign-in failed (%s): %s" % (response.status_code, response.text[:300]))
        data = response.json()
        _access_tokens[cache_key] = (data['access_token'], now + int(data.get('expires_in', 3600)))
        return data['access_token']

    @api.model
    def _mech_post(self, info, access_token, message, validate_only=False):
        body = {'message': message}
        if validate_only:
            body['validate_only'] = True
        return requests.post(
            FCM_SEND_URL % self._mech_project_id(info),
            headers={'Authorization': 'Bearer %s' % access_token,
                     'Content-Type': 'application/json; charset=utf-8'},
            data=json.dumps(body), timeout=HTTP_TIMEOUT)

    @api.model
    def _mech_send_one(self, message, validate_only=False):
        """Send one message now. Returns a text for the administrator; raises UserError."""
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(_("Only administrators can test push notifications."))
        info = self._mech_info()
        if not info:
            raise UserError(_("Upload the Firebase key file first (Settings > Mobile App)."))
        try:
            response = self._mech_post(info, self._mech_access_token(info), message, validate_only)
            if not response.ok:
                raise FcmError("FCM answered %s: %s" % (response.status_code, response.text[:300]))
        except (FcmError, requests.RequestException) as exc:
            raise UserError('\n\n'.join(filter(None, [error_hint(str(exc)), str(exc)])))
        return info['client_email']


class MechFcmKeyWizard(models.TransientModel):
    _name = 'mech.fcm.key.wizard'
    _description = 'Upload the Firebase key file'

    # attachment=False: the file is never written to the filestore / attachments
    key_file = fields.Binary(string='Key File (JSON)', attachment=False)
    key_filename = fields.Char()

    def action_upload(self):
        self.ensure_one()
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(_("Only administrators can upload the Firebase key."))
        if not self.key_file:
            raise UserError(_("Choose the key file."))
        record = self.env['mech.fcm.credential']._mech_store(self.key_file.content)
        self.key_file = False               # keep no second copy in the wizard table
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {'type': 'success', 'message': _("Firebase key saved for project %s.", record.project_id),
                       'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}},
        }

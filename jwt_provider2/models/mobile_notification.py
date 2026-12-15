# -*- coding: utf-8 -*-
"""
Mobile app notifications (new in 20.0.1.8.0).

mech.mobile.device         one row per phone: the FCM push token the app registers
                           (POST /api/mech/devices), the platform and the app language.
mech.mobile.notification   the in-app notification list (GET /api/mech/notifications);
                           each one is also sent as a push to the employee's phones.

Push messages go through Firebase Cloud Messaging (HTTP v1 API) when a service account is
set in Settings > General Settings > Mobile App > Push Notifications (system parameter
jwt_provider2.fcm_service_account = the service-account JSON from the Firebase console).
Without it the notification is still listed in the app; only the push is skipped.

The push is sent after the database transaction is committed, so a push is never sent for
a change that was rolled back.
"""
import json
import logging
import time

import jwt
import requests

from odoo import SUPERUSER_ID, api, fields, models

_logger = logging.getLogger(__name__)

FCM_SERVICE_ACCOUNT_PARAM = 'jwt_provider2.fcm_service_account'
FCM_SCOPE = 'https://www.googleapis.com/auth/firebase.messaging'
FCM_SEND_URL = 'https://fcm.googleapis.com/v1/projects/%s/messages:send'
DEFAULT_TOKEN_URI = 'https://oauth2.googleapis.com/token'
HTTP_TIMEOUT = 10
_fcm_tokens = {}            # client_email -> (access_token, expires_at)

PLATFORMS = [('android', 'Android'), ('ios', 'iOS')]
APP_LANGUAGES = ('en_US', 'ta_IN', 'hi_IN')

# Push / list texts per language. {placeholders} are filled from the event values.
# NOTE: Tamil and Hindi texts should be checked by a native speaker before go-live.
MESSAGES = {
    'rfq_rejected': {
        'en_US': ("RFQ rejected", "{number} was rejected: {reason}. Tap to fix and resubmit."),
        'ta_IN': ("RFQ நிராகரிக்கப்பட்டது",
                  "{number} நிராகரிக்கப்பட்டது: {reason}. சரிசெய்து மீண்டும் அனுப்ப தட்டவும்."),
        'hi_IN': ("RFQ अस्वीकृत", "{number} अस्वीकृत किया गया: {reason}. सुधारकर दोबारा भेजने के लिए टैप करें।"),
    },
    'rfq_approved': {
        'en_US': ("RFQ approved", "{number} was approved."),
        'ta_IN': ("RFQ அங்கீகரிக்கப்பட்டது", "{number} அங்கீகரிக்கப்பட்டது."),
        'hi_IN': ("RFQ स्वीकृत", "{number} स्वीकृत किया गया।"),
    },
    'rfq_lost': {
        'en_US': ("RFQ lost", "{number} was marked lost: {reason}."),
        'ta_IN': ("RFQ இழக்கப்பட்டது", "{number} இழக்கப்பட்டதாகக் குறிக்கப்பட்டது: {reason}."),
        'hi_IN': ("RFQ खो गया", "{number} को खोया हुआ चिह्नित किया गया: {reason}।"),
    },
    'rfq_extension_approved': {
        'en_US': ("Deadline extended", "{number}: the new deadline is {deadline}."),
        'ta_IN': ("காலக்கெடு நீட்டிக்கப்பட்டது", "{number}: புதிய காலக்கெடு {deadline}."),
        'hi_IN': ("समय-सीमा बढ़ाई गई", "{number}: नई समय-सीमा {deadline} है।"),
    },
    'rfq_extension_refused': {
        'en_US': ("Deadline extension refused", "{number}: {reason}"),
        'ta_IN': ("காலக்கெடு நீட்டிப்பு நிராகரிக்கப்பட்டது", "{number}: {reason}"),
        'hi_IN': ("समय-सीमा विस्तार अस्वीकृत", "{number}: {reason}"),
    },
}

NOTIFICATION_TYPES = [
    ('rfq_rejected', 'RFQ rejected'),
    ('rfq_approved', 'RFQ approved'),
    ('rfq_lost', 'RFQ lost'),
    ('rfq_extension_approved', 'Deadline extension approved'),
    ('rfq_extension_refused', 'Deadline extension refused'),
    ('other', 'Other'),
]


class _SafeDict(dict):
    def __missing__(self, key):
        return ''


def render_message(event, lang, values):
    texts = MESSAGES.get(event) or {}
    title, body = texts.get(lang) or texts.get('en_US') or (event, '')
    values = _SafeDict({k: ('' if v is None else v) for k, v in values.items()})
    if isinstance(values.get('reason'), str):
        values['reason'] = values['reason'].strip().rstrip('.。।').strip()   # the text adds its own full stop
    return title.format_map(values), body.format_map(values).replace(': .', '.').strip()


class MechMobileDevice(models.Model):
    _name = 'mech.mobile.device'
    _description = 'Mobile App Device (push token)'
    _order = 'last_seen desc, id desc'

    employee_id = fields.Many2one('hr.employee', required=True, ondelete='cascade', index=True,
                                  context={'active_test': False})
    company_id = fields.Many2one(related='employee_id.company_id', store=True)
    push_token = fields.Char(required=True, index=True, copy=False)
    platform = fields.Selection(PLATFORMS)
    lang = fields.Char(string='App Language')
    app_version = fields.Char()
    last_seen = fields.Datetime(default=fields.Datetime.now)
    active = fields.Boolean(default=True)
    last_error = fields.Char(readonly=True)

    _push_token_uniq = models.Constraint('UNIQUE(push_token)', "A push token can belong to one device only.")

    @api.model
    def _mech_register(self, employee, token, platform=None, lang=None, app_version=None):
        '''Create or move the token to this employee (a phone can change hands).'''
        device = self.sudo().with_context(active_test=False).search([('push_token', '=', token)], limit=1)
        vals = {
            'employee_id': employee.id,
            'platform': platform or (device.platform if device else False),
            'lang': lang or (device.lang if device else False),
            'app_version': app_version or (device.app_version if device else False),
            'last_seen': fields.Datetime.now(),
            'active': True,
            'last_error': False,
        }
        if device:
            device.write(vals)
        else:
            device = self.sudo().create(dict(vals, push_token=token))
        return device


class MechMobileNotification(models.Model):
    _name = 'mech.mobile.notification'
    _description = 'Mobile App Notification'
    _order = 'create_date desc, id desc'

    employee_id = fields.Many2one('hr.employee', required=True, ondelete='cascade', index=True,
                                  context={'active_test': False})
    company_id = fields.Many2one(related='employee_id.company_id', store=True)
    notification_type = fields.Selection(NOTIFICATION_TYPES, string='Type', required=True, default='other',
                                         index=True)
    title = fields.Char(required=True)
    body = fields.Text()
    deep_link = fields.Char(help="Screen the app opens, e.g. app://crm/rfq/318")
    payload = fields.Text(help="JSON data sent with the push")
    res_model = fields.Char(index=True)
    res_id = fields.Integer(index=True)
    is_read = fields.Boolean(string='Read', index=True)
    read_date = fields.Datetime()
    push_state = fields.Selection([
        ('pending', 'Pending'),
        ('sent', 'Sent'),
        ('failed', 'Failed'),
        ('skipped', 'Not sent'),
    ], default='pending', readonly=True)
    push_info = fields.Char(readonly=True, help="Why the push was not sent, or the error")

    # ---------------------------------------------------------------------------------
    @api.model
    def _notify(self, employee, event, values, deep_link=None, res_model=None, res_id=None):
        '''
        Add a notification to the employee's list and push it to the employee's phones
        (after commit). Texts are in the language picked in the app.
        '''
        employee = employee.sudo()
        if not employee:
            return self.browse()
        lang = employee.mobile_lang if employee.mobile_lang in APP_LANGUAGES else 'en_US'
        title, body = render_message(event, lang, values)
        data = {k: ('' if v is None else str(v)) for k, v in values.items()}
        data.update({'type': event, 'deep_link': deep_link or ''})
        notification = self.sudo().create({
            'employee_id': employee.id,
            'notification_type': event if event in dict(NOTIFICATION_TYPES) else 'other',
            'title': title,
            'body': body,
            'deep_link': deep_link or False,
            'payload': json.dumps(data, ensure_ascii=False),
            'res_model': res_model or False,
            'res_id': res_id or 0,
        })
        notification._schedule_push()
        return notification

    def _schedule_push(self):
        ids = self.ids
        dbname = self.env.cr.dbname

        @self.env.cr.postcommit.add
        def _send_after_commit():
            try:
                registry = self.env.registry
                with registry.cursor() as cr:
                    env = api.Environment(cr, SUPERUSER_ID, {})
                    env['mech.mobile.notification'].browse(ids).exists()._push_send()
            except Exception:
                _logger.exception("Push notification(s) %s could not be sent (db %s)", ids, dbname)

    # ---------------------------------------------------------------------------------
    # Firebase Cloud Messaging (HTTP v1)
    # ---------------------------------------------------------------------------------
    def _fcm_credentials(self):
        raw = self.env['ir.config_parameter'].sudo().get_str(FCM_SERVICE_ACCOUNT_PARAM) or ''
        if not raw.strip():
            return None
        try:
            info = json.loads(raw)
            if not all(info.get(k) for k in ('client_email', 'private_key', 'project_id')):
                raise ValueError("client_email, private_key or project_id missing")
            return info
        except ValueError as exc:
            _logger.error("Push notifications: %s is not a valid service-account JSON (%s)",
                          FCM_SERVICE_ACCOUNT_PARAM, exc)
            return None

    @staticmethod
    def _fcm_access_token(info):
        cached = _fcm_tokens.get(info['client_email'])
        now = int(time.time())
        if cached and cached[1] > now + 60:
            return cached[0]
        token_uri = info.get('token_uri') or DEFAULT_TOKEN_URI
        assertion = jwt.encode({
            'iss': info['client_email'],
            'scope': FCM_SCOPE,
            'aud': token_uri,
            'iat': now,
            'exp': now + 3600,
        }, info['private_key'], algorithm='RS256')
        response = requests.post(token_uri, data={
            'grant_type': 'urn:ietf:params:oauth:grant-type:jwt-bearer',
            'assertion': assertion,
        }, timeout=HTTP_TIMEOUT)
        response.raise_for_status()
        data = response.json()
        _fcm_tokens[info['client_email']] = (data['access_token'], now + int(data.get('expires_in', 3600)))
        return data['access_token']

    def _push_send(self):
        info = self._fcm_credentials()
        Device = self.env['mech.mobile.device'].sudo()
        for notification in self.filtered(lambda n: n.push_state == 'pending'):
            employee = notification.employee_id
            if not employee.mobile_notifications_enabled:
                notification.write({'push_state': 'skipped', 'push_info': "Notifications are off in the app"})
                continue
            devices = Device.search([('employee_id', '=', employee.id)])
            if not devices:
                notification.write({'push_state': 'skipped', 'push_info': "No device registered"})
                continue
            if not info:
                notification.write({'push_state': 'skipped', 'push_info': "Push (FCM) is not configured"})
                continue
            try:
                access_token = self._fcm_access_token(info)
            except Exception as exc:
                _logger.exception("Push notifications: could not get an FCM access token")
                notification.write({'push_state': 'failed', 'push_info': str(exc)[:250]})
                continue

            data = json.loads(notification.payload or '{}')
            data['notification_id'] = str(notification.id)
            sent, errors = 0, []
            for device in devices:
                message = {
                    'token': device.push_token,
                    'notification': {'title': notification.title, 'body': notification.body or ''},
                    'data': data,
                    'android': {'priority': 'high', 'notification': {'sound': 'default'}},
                    'apns': {'payload': {'aps': {'sound': 'default'}}},
                }
                try:
                    response = requests.post(
                        FCM_SEND_URL % info['project_id'],
                        headers={'Authorization': 'Bearer %s' % access_token,
                                 'Content-Type': 'application/json; charset=utf-8'},
                        data=json.dumps({'message': message}), timeout=HTTP_TIMEOUT)
                except requests.RequestException as exc:
                    errors.append(str(exc))
                    continue
                if response.ok:
                    sent += 1
                    continue
                text = response.text[:250]
                errors.append(text)
                # the app was uninstalled or the token was refreshed: stop using it
                if response.status_code == 404 or 'UNREGISTERED' in text or \
                        (response.status_code == 400 and 'registration token' in text.lower()):
                    device.write({'active': False, 'last_error': text})
            notification.write({
                'push_state': 'sent' if sent else 'failed',
                'push_info': ("Sent to %d device(s)" % sent) if sent else '; '.join(errors)[:250],
            })

    def action_mark_read(self):
        self.filtered(lambda n: not n.is_read).write({'is_read': True, 'read_date': fields.Datetime.now()})
        return True

    def action_resend_push(self):
        self.write({'push_state': 'pending', 'push_info': False})
        self._schedule_push()
        return True

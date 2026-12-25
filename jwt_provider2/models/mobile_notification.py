# -*- coding: utf-8 -*-
"""
Mobile app notifications (new in 20.0.1.8.0).

mech.mobile.device         one row per phone: the FCM push token the app registers
                           (POST /api/mech/devices), the platform and the app language.
mech.mobile.notification   the in-app notification list (GET /api/mech/notifications);
                           each one is also sent as a push to the employee's phones.

Push messages go through Firebase Cloud Messaging (HTTP v1 API) once the service-account
key file is uploaded in Settings > Mobile App > Push Notifications (see fcm.py).
Without it the notification is still listed in the app; only the push is skipped.

The push is sent after the database transaction is committed, so a push is never sent for
a change that was rolled back.
"""
import json
import logging

import requests

from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import UserError

from .fcm import error_hint
from .push_sound import platform_blocks, sound_settings

_logger = logging.getLogger(__name__)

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
    # Tamil / Hindi: please have a native speaker check these too.
    'overtime_approved': {
        'en_US': ("Overtime approved", "{number} of {date} was approved: {hours} hours."),
        'ta_IN': ("கூடுதல் நேரம் அங்கீகரிக்கப்பட்டது", "{date} அன்றைய {number} அங்கீகரிக்கப்பட்டது: {hours} மணி."),
        'hi_IN': ("ओवरटाइम स्वीकृत", "{date} का {number} स्वीकृत किया गया: {hours} घंटे।"),
    },
    'overtime_rejected': {
        'en_US': ("Overtime rejected", "{number} of {date} was rejected. {reason}"),
        'ta_IN': ("கூடுதல் நேரம் நிராகரிக்கப்பட்டது", "{date} அன்றைய {number} நிராகரிக்கப்பட்டது. {reason}"),
        'hi_IN': ("ओवरटाइम अस्वीकृत", "{date} का {number} अस्वीकृत किया गया। {reason}"),
    },
    'leave_approved': {
        'en_US': ("Leave approved", "Your {leave_type} ({period}) was approved."),
        'ta_IN': ("விடுப்பு அங்கீகரிக்கப்பட்டது", "உங்கள் {leave_type} ({period}) அங்கீகரிக்கப்பட்டது."),
        'hi_IN': ("छुट्टी स्वीकृत", "आपकी {leave_type} ({period}) स्वीकृत की गई।"),
    },
    'leave_rejected': {
        'en_US': ("Leave rejected", "Your {leave_type} ({period}) was rejected."),
        'ta_IN': ("விடுப்பு நிராகரிக்கப்பட்டது", "உங்கள் {leave_type} ({period}) நிராகரிக்கப்பட்டது."),
        'hi_IN': ("छुट्टी अस्वीकृत", "आपकी {leave_type} ({period}) अस्वीकृत की गई।"),
    },
    # Shift reminders (cron, see schedule_reminder.py). Tamil / Hindi: native speaker check please.
    'checkin_reminder': {
        'en_US': ("Check-in reminder", "Your shift starts at {time}. Don't forget to check in."),
        'ta_IN': ("செக்-இன் நினைவூட்டல்", "உங்கள் பணி {time} மணிக்குத் தொடங்குகிறது. செக்-இன் செய்ய மறக்காதீர்கள்."),
        'hi_IN': ("चेक-इन रिमाइंडर", "आपकी शिफ्ट {time} बजे शुरू होती है। चेक-इन करना न भूलें।"),
    },
    'checkout_reminder': {
        'en_US': ("Check-out reminder", "Your shift ends at {time}. Don't forget to check out."),
        'ta_IN': ("செக்-அவுட் நினைவூட்டல்", "உங்கள் பணி {time} மணிக்கு முடிகிறது. செக்-அவுட் செய்ய மறக்காதீர்கள்."),
        'hi_IN': ("चेक-आउट रिमाइंडर", "आपकी शिफ्ट {time} बजे समाप्त होती है। चेक-आउट करना न भूलें।"),
    },
}

NOTIFICATION_TYPES = [
    ('rfq_rejected', 'RFQ rejected'),
    ('rfq_approved', 'RFQ approved'),
    ('rfq_lost', 'RFQ lost'),
    ('rfq_extension_approved', 'Deadline extension approved'),
    ('rfq_extension_refused', 'Deadline extension refused'),
    ('overtime_approved', 'Overtime approved'),
    ('overtime_rejected', 'Overtime rejected'),
    ('leave_approved', 'Leave approved'),
    ('leave_rejected', 'Leave rejected'),
    ('checkin_reminder', 'Check-in reminder'),
    ('checkout_reminder', 'Check-out reminder'),
    ('other', 'Other'),
]


def _push_message(token, title, body, data=None, event=None, sound_cfg=None):
    """FCM HTTP v1 message. Every push has a notification part, so it always names the app's own sound
    (channel_id, android sound and aps sound, see push_sound.py). Every data value must be a string."""
    message = {
        'token': token,
        'notification': {'title': title, 'body': body or ''},
        **platform_blocks(event or (data or {}).get('type'), sound_cfg),
    }
    if data:
        message['data'] = {k: '' if v is None else str(v) for k, v in data.items()}
    return message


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
    session_id = fields.Many2one('jwt_provider.access_token', string='App Session',
                                 ondelete='set null', index=True, copy=False)
    platform = fields.Selection(PLATFORMS)
    lang = fields.Char(string='App Language')
    app_version = fields.Char()
    last_seen = fields.Datetime(default=fields.Datetime.now)
    active = fields.Boolean(default=True)
    last_error = fields.Char(readonly=True)

    _push_token_uniq = models.Constraint('UNIQUE(push_token)', "A push token can belong to one device only.")

    @api.model
    def _mech_register(self, employee, token, platform=None, lang=None, app_version=None, session=None):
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
            'session_id': session.id if session else False,
        }
        if device:
            device.write(vals)
        else:
            device = self.sudo().create(dict(vals, push_token=token))
        return device


    def action_send_test_push(self):
        """Send a real push to this phone, to check the whole chain."""
        self.ensure_one()
        Fcm = self.env['mech.fcm.credential']
        if not Fcm.sudo()._mech_is_enabled():
            raise UserError(_("Push notifications are switched off in Settings > Mobile App."))
        sound_cfg = sound_settings(self.env['ir.config_parameter'].sudo())
        Fcm._mech_send_one(_push_message(self.push_token, "Test notification",
                                         "Push notifications from Odoo are working.", {'type': 'other'},
                                         'other', sound_cfg))
        return {'type': 'ir.actions.client', 'tag': 'display_notification',
                'params': {'type': 'success', 'message': _("Firebase accepted the test message.")}}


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
    dedupe_key = fields.Char(index=True, copy=False,
                             help="Makes sure a recurring notification (e.g. a shift reminder) is sent once.")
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
    def _notify(self, employee, event, values, deep_link=None, res_model=None, res_id=None, dedupe_key=None):
        '''
        Add a notification to the employee's list and push it to the employee's phones
        (after commit). Texts are in the language picked in the app.
        With dedupe_key, nothing is sent when the employee already got a notification with that key.
        '''
        employee = employee.sudo()
        if not employee:
            return self.browse()
        if dedupe_key and self.sudo().search_count(
                [('employee_id', '=', employee.id), ('dedupe_key', '=', dedupe_key)]):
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
            'dedupe_key': dedupe_key or False,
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
    # Firebase Cloud Messaging (see fcm.py for the key and the calls to Google)
    # ---------------------------------------------------------------------------------
    def _push_send(self):
        Fcm = self.env['mech.fcm.credential'].sudo()
        enabled = Fcm._mech_is_enabled()
        info = Fcm._mech_info() if enabled else None
        sound_cfg = sound_settings(self.env['ir.config_parameter'].sudo())
        Device = self.env['mech.mobile.device'].sudo()
        for notification in self.filtered(lambda n: n.push_state == 'pending'):
            employee = notification.employee_id
            if not employee.mobile_notifications_enabled:
                notification.write({'push_state': 'skipped', 'push_info': "Notifications are off in the app"})
                continue
            devices = Device.search([('employee_id', '=', employee.id)]).filtered(
                lambda d: not d.session_id or not d.session_id.is_expired)   # no push after the session ended
            if not devices:
                notification.write({'push_state': 'skipped', 'push_info': "No device registered"})
                continue
            if not enabled:
                notification.write({'push_state': 'skipped', 'push_info': "Push is switched off in Settings"})
                continue
            if not info:
                notification.write({'push_state': 'skipped', 'push_info': "Push (FCM) is not configured"})
                continue
            try:
                access_token = Fcm._mech_access_token(info)
            except Exception as exc:
                _logger.exception("Push notifications: could not get an FCM access token")
                notification.write({'push_state': 'failed', 'push_info': str(exc)[:250]})
                continue

            data = json.loads(notification.payload or '{}')
            data['notification_id'] = str(notification.id)
            sent, errors = 0, []
            for device in devices:
                message = _push_message(device.push_token, notification.title, notification.body, data,
                                        notification.notification_type, sound_cfg)
                try:
                    response = Fcm._mech_post(info, access_token, message)
                except requests.RequestException as exc:
                    errors.append(str(exc))
                    continue
                if response.ok:
                    sent += 1
                    continue
                text = response.text[:600]
                errors.append(' '.join(filter(None, [error_hint(text), text])))
                # the app was uninstalled or the token was refreshed: stop using it
                if 'UNREGISTERED' in text or \
                        (response.status_code == 400 and 'registration token' in text.lower()):
                    device.write({'active': False, 'last_error': text[:250]})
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

# -*- coding: utf-8 -*-
"""
MechSculpt ESS - push devices and the notification list (new in 20.0.1.8.0)

POST /api/mech/devices                         Bearer: {"push_token": "...", "platform": "android", "lang": "ta_IN",
                                                        "app_version": "1.2.0"}  (app start / after sign-in)
POST /api/mech/devices/unregister              Bearer: {"push_token": "..."}  (also done by logout with push_token)
GET  /api/mech/notifications?page=1&limit=20   Bearer: rows id, type, title, body, created_at, read, deep_link
                                               (?unread=true for unread only)
POST /api/mech/notifications/<id>/read         Bearer: mark one as read
POST /api/mech/notifications/read-all          Bearer: mark all as read

Push event "rfq_rejected" (sent when the RFQ approver rejects an RFQ in Odoo):
    data = {"type": "rfq_rejected", "rfq_id": "318", "rfq_number": "RFQ-HM-26-0919",
            "reason": "Drawing missing", "deep_link": "app://crm/rfq/318", "notification_id": "77"}
Other events: rfq_approved, rfq_lost, rfq_extension_approved, rfq_extension_refused.
Texts follow the language picked in the app (en_US, ta_IN, hi_IN).
"""
import json
import logging

from odoo import fields, http
from odoo.http import request

from .api_mech import _response, _body, _json_api, _pagination, _page_info
from .api_employee import _current_employee, _input, _iso, _to_bool
from ..models.mobile_notification import PLATFORMS, APP_LANGUAGES

_logger = logging.getLogger(__name__)

PLATFORM_VALUES = [p[0] for p in PLATFORMS]
MAX_TOKEN_LENGTH = 4096


def _notification_data(notification):
    try:
        payload = json.loads(notification.payload or '{}')
    except ValueError:
        payload = {}
    return {
        'id': notification.id,
        'type': notification.notification_type,
        'title': notification.title,
        'body': notification.body or '',
        'created_at': _iso(notification.create_date),
        'read': notification.is_read,
        'deep_link': notification.deep_link or None,
        'data': payload,
    }


def _unread(employee):
    return request.env['mech.mobile.notification'].sudo().search_count(
        [('employee_id', '=', employee.id), ('is_read', '=', False)])


class MechNotificationController(http.Controller):

    # ---------------- devices -------------------------------------------------
    @http.route('/api/mech/devices', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def register_device(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        body = _body()
        token = str(_input(body, kw, 'push_token', 'pushToken', 'fcm_token', 'token') or '').strip()
        platform = str(_input(body, kw, 'platform') or '').strip().lower()
        lang = str(_input(body, kw, 'lang', 'language') or '').strip()
        app_version = str(_input(body, kw, 'app_version', 'appVersion', 'version') or '').strip()[:32]
        if not token:
            return _response(False, 400, {'message': "push_token is required"})
        if len(token) > MAX_TOKEN_LENGTH:
            return _response(False, 400, {'message': "push_token is too long"})
        if platform and platform not in PLATFORM_VALUES:
            return _response(False, 400, {'message': "platform must be one of: %s" % ', '.join(PLATFORM_VALUES)})
        if lang and lang not in APP_LANGUAGES:
            return _response(False, 400, {'message': "lang must be one of: %s" % ', '.join(APP_LANGUAGES)})

        device = request.env['mech.mobile.device'].sudo()._mech_register(
            employee, token, platform=platform or None, lang=lang or None, app_version=app_version or None, session=record)
        if lang and employee.sudo().mobile_lang != lang:
            employee.sudo().write({'mobile_lang': lang})      # push texts follow the app language
        return _response(True, 200, {
            'message': "Device registered",
            'deviceId': device.id,
            'platform': device.platform or None,
            'lang': device.lang or None,
            'notificationsEnabled': bool(employee.sudo().mobile_notifications_enabled),
        })

    @http.route('/api/mech/devices/unregister', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def unregister_device(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        token = str(_input(_body(), kw, 'push_token', 'pushToken', 'fcm_token', 'token') or '').strip()
        if not token:
            return _response(False, 400, {'message': "push_token is required"})
        request.env['mech.mobile.device'].sudo().search([
            ('push_token', '=', token), ('employee_id', '=', employee.id)]).write({'active': False})
        return _response(True, 200, {'message': "Device removed"})

    # ---------------- notification list ----------------------------------------
    @http.route('/api/mech/notifications', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def notifications(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        page, limit, offset, error = _pagination(kw)
        if error:
            return error
        domain = [('employee_id', '=', employee.id)]
        if _to_bool(kw.get('unread')):
            domain.append(('is_read', '=', False))
        Notification = request.env['mech.mobile.notification'].sudo()
        total = Notification.search_count(domain)
        rows = Notification.search(domain, offset=offset, limit=limit)
        return _response(True, 200, {
            'notifications': [_notification_data(n) for n in rows],
            'count': len(rows),
            'unreadCount': _unread(employee),
            'pagination': _page_info(page, limit, total),
        })

    @http.route('/api/mech/notifications/<int:notification_id>/read', type='http', auth='public',
                methods=['POST'], csrf=False, cors='*', save_session=False)
    @_json_api
    def notification_read(self, notification_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        notification = request.env['mech.mobile.notification'].sudo().search(
            [('id', '=', notification_id), ('employee_id', '=', employee.id)], limit=1)
        if not notification:
            return _response(False, 404, {'message': "Notification not found"})
        notification.action_mark_read()
        return _response(True, 200, {
            'message': "Notification marked as read",
            'notification': _notification_data(notification),
            'unreadCount': _unread(employee),
        })

    @http.route('/api/mech/notifications/read-all', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def notifications_read_all(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        unread = request.env['mech.mobile.notification'].sudo().search(
            [('employee_id', '=', employee.id), ('is_read', '=', False)])
        unread.write({'is_read': True, 'read_date': fields.Datetime.now()})
        return _response(True, 200, {'message': "All notifications marked as read",
                                     'marked': len(unread), 'unreadCount': 0})

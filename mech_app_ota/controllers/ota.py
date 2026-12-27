# -*- coding: utf-8 -*-
"""
OTA updates for the mobile app. The access token is optional on all three routes.

GET  /api/mech/app/ota/check?platform=android&build=42&bundleVersion=3&deviceId=8f2c
GET  /api/mech/app/ota/download/<bundle_id>
POST /api/mech/app/ota/report   {"bundleId": 17, "deviceId": "8f2c", "status": "failed", "error": "..."}
"""
from odoo import http
from odoo.http import request

from odoo.addons.jwt_provider2.controllers.api_app_info import _optional_employee
from odoo.addons.jwt_provider2.controllers.api_employee import _use_api_user
from odoo.addons.jwt_provider2.controllers.api_mech import _body, _json_api, _response

from ..models.mech_app_bundle import BUNDLE_FILE_NAMES
from ..models.mech_app_bundle_event import STATUSES

STATUS_VALUES = [s[0] for s in STATUSES]
MAX_DEVICE_ID = 128
MAX_ERROR = 2000


def _bad(message, status=400):
    return _response(False, status, {'message': message})


def _number(value, default=None):
    value = str(value if value is not None else '').strip()
    if not value:
        return default
    return int(value) if value.isascii() and value.isdigit() and len(value) <= 9 else None


class MechOtaController(http.Controller):

    @http.route('/api/mech/app/ota/check', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def check(self, **kw):
        platform = str(kw.get('platform') or '').strip().lower()
        build = _number(kw.get('build'))
        current = _number(kw.get('bundleVersion'), default=0)
        device_id = str(kw.get('deviceId') or '').strip()
        if platform not in BUNDLE_FILE_NAMES:
            return _bad("platform must be one of: %s" % ', '.join(BUNDLE_FILE_NAMES))
        if not build:
            return _bad("build must be the native build number")
        if current is None:
            return _bad("bundleVersion must be a number")
        if len(device_id) > MAX_DEVICE_ID:
            return _bad("deviceId is too long")

        employee = _optional_employee(kw)       # an expired token never blocks the check
        action, bundle = request.env['mech.app.bundle']._resolve(
            platform, build, current, device_id, company=employee.company_id if employee else None)
        response = _response(True, 200, {
            'action': action,
            'bundle': bundle._to_api(request.httprequest.url_root) if bundle else None,
        })
        response.headers['Cache-Control'] = 'no-store'
        return response

    @http.route('/api/mech/app/ota/download/<int:bundle_id>', type='http', auth='public',
                methods=['GET'], csrf=False, cors='*', save_session=False)
    def download(self, bundle_id, **kw):
        bundle = request.env['mech.app.bundle'].sudo().browse(bundle_id).exists()
        if not bundle or bundle.state != 'published':
            return _bad("Bundle not available", 404)
        stream = request.env['ir.binary'].sudo()._get_stream_from(
            bundle, 'bundle_file', mimetype='application/zip',
            filename='%s-%d-%d.zip' % (bundle.platform, bundle.runtime_build, bundle.bundle_version))
        stream.public = True
        return stream.get_response(as_attachment=True, immutable=True)

    @http.route('/api/mech/app/ota/report', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def report(self, **kw):
        body = _body()
        bundle_id = _number(body.get('bundleId'))
        device_id = str(body.get('deviceId') or '').strip()
        status = str(body.get('status') or '').strip()
        if not bundle_id:
            return _bad("bundleId is required")
        if not device_id or len(device_id) > MAX_DEVICE_ID:
            return _bad("deviceId is required (up to %d characters)" % MAX_DEVICE_ID)
        if status not in STATUS_VALUES:
            return _bad("status must be one of: %s" % ', '.join(STATUS_VALUES))
        # switch user before anything is read from request.env: the report is saved
        # under the API user, with or without a token
        _use_api_user()
        employee = _optional_employee(kw)
        bundle = request.env['mech.app.bundle'].sudo().browse(bundle_id).exists()
        if not bundle or bundle.state == 'draft':     # a rolled back bundle can still be reported
            return _bad("Bundle not found", 404)
        request.env['mech.app.bundle.event']._record(
            bundle, device_id, status, error=str(body.get('error') or '')[:MAX_ERROR],
            employee=employee)
        return _response(True, 200, None)

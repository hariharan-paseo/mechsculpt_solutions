"""
MechSculpt ESS - signed-in devices (new in 20.0.1.24.0), Bearer token

GET  /api/mech/employee/sessions               active sessions, last used first
POST /api/mech/employee/sessions/<id>/revoke   sign one other device out
POST /api/mech/employee/logout-all             end every session, this one included
"""
import logging

from odoo import fields, http
from odoo.http import request

from .api_mech import _response, _json_api
from .api_employee import _current_employee, _iso

_logger = logging.getLogger(__name__)


def _sessions(employee):
    records = request.env['jwt_provider.access_token'].sudo().search(
        [('employee_id', '=', employee.id), ('expires', '>', fields.Datetime.now())])
    return records.sorted(lambda r: (r.last_active or r.create_date, r.id), reverse=True)


class MechSessionController(http.Controller):

    @http.route('/api/mech/employee/sessions', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def sessions(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        sessions = [{
            'id': s.id,
            'device': s.device_name or "Unknown device",
            'platform': s.platform or 'web',
            'city': s.city or None,
            'lastActiveAt': _iso(s.last_active or s.create_date),
            'isCurrent': s.id == record.id,
        } for s in _sessions(employee)]
        return _response(True, 200, {'sessions': sessions, 'count': len(sessions)})

    @http.route('/api/mech/employee/sessions/<int:session_id>/revoke', type='http', auth='public',
                methods=['POST'], csrf=False, cors='*', save_session=False)
    @_json_api
    def revoke(self, session_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        if session_id == record.id:
            return _response(False, 400, {'message': "Use Sign out to end the session on this device"})
        session = _sessions(employee).filtered(lambda s: s.id == session_id)
        if not session:
            return _response(False, 404, {'message': "Session not found"})
        session.unlink()
        _logger.info("Session %s of employee %s (id %s) signed out from app", session_id, employee.name, employee.id)
        return _response(True, 200, {'message': "Device signed out"})

    @http.route('/api/mech/employee/logout-all', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def logout_all(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        employee._mobile_revoke_tokens()          # every session and every push token
        _logger.info("Employee %s (id %s) signed out of all devices", employee.name, employee.id)
        return _response(True, 200, {'message': "Signed out of all devices"})

# -*- coding: utf-8 -*-
"""REST endpoints for the mobile app (overtime start/stop/list).

Authentication re-uses the Bearer JWT of ``paseo_ms_jwt_auth``. If that module (or PyJWT) is not
available the endpoints are simply not registered and the rest of HRMS keeps working.
"""
import json
import logging

from dateutil.relativedelta import relativedelta

from odoo import fields, http
from odoo.http import Response, request

_logger = logging.getLogger(__name__)

try:
    from odoo.addons.paseo_ms_jwt_auth.controllers.helpers import (
        CONTENT_TYPE, STATUS_OK, STATUS_ERROR, STATUS_UNAUTHORIZED, GET_PARAMS, POST_PARAMS)
    from odoo.addons.paseo_ms_jwt_auth.controllers.main import _jwt_authenticate, _as_user_env
    JWT_AVAILABLE = True
except Exception:  # pragma: no cover - optional dependency
    JWT_AVAILABLE = False
    _logger.info("paseo_ms_jwt_auth not available: HRMS overtime REST API disabled")


def _ok(data):
    return Response(json.dumps(data, default=str), **CONTENT_TYPE, **STATUS_OK)


def _err(message, status=None):
    return Response(json.dumps({'message': message}), **CONTENT_TYPE, **(status or STATUS_ERROR))


def _to_dict(rec):
    return {
        'id': rec.id, 'name': rec.name, 'start': rec.start_datetime, 'end': rec.end_datetime,
        'hours': rec.hours, 'day_type': rec.day_type, 'state': rec.state, 'reason': rec.reason or '',
        'running': rec.is_running,
    }


if JWT_AVAILABLE:
    class HrmsOvertimeApi(http.Controller):

        def _auth(self):
            uid, _payload = _jwt_authenticate()
            return _as_user_env(uid)

        @http.route('/api/hrms/overtime', **GET_PARAMS)
        def overtime_list(self, month=None, **kw):
            try:
                env = self._auth()
            except Exception as e:
                return _err(str(e), STATUS_UNAUTHORIZED)
            emp = env.user.employee_id
            domain = [('employee_id', '=', emp.id)]
            if month:  # YYYY-MM
                start = fields.Date.to_date(month + '-01')
                domain += [('date', '>=', start), ('date', '<', start + relativedelta(months=1))]
            recs = env['hr.overtime.request'].search(domain, limit=200)
            return _ok({'items': [_to_dict(r) for r in recs]})

        @http.route('/api/hrms/overtime/start', **POST_PARAMS)
        def overtime_start(self, **kw):
            try:
                env = self._auth()
            except Exception as e:
                return _err(str(e), STATUS_UNAUTHORIZED)
            try:
                body = json.loads(request.httprequest.get_data(as_text=True) or '{}')
                rec = env['hr.overtime.request'].api_start(reason=body.get('reason'))
                return _ok(_to_dict(rec))
            except Exception as e:
                return _err(str(getattr(e, 'args', [e])[0] or e))

        @http.route('/api/hrms/overtime/stop', **POST_PARAMS)
        def overtime_stop(self, **kw):
            try:
                env = self._auth()
            except Exception as e:
                return _err(str(e), STATUS_UNAUTHORIZED)
            try:
                rec = env['hr.overtime.request'].api_stop(submit=True)
                return _ok(_to_dict(rec))
            except Exception as e:
                return _err(str(getattr(e, 'args', [e])[0] or e))

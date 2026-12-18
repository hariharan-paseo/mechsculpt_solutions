# -*- coding: utf-8 -*-
"""
Attendance and overtime report downloads (employee Bearer token).

GET /api/mech/reports/attendance?date_from=2026-11-01&date_to=2026-12-18&format=pdf
GET /api/mech/reports/overtime?date_from=2026-11-01&date_to=2026-12-18&format=xlsx

  date_from, date_to  YYYY-MM-DD, at most one year. Both left out = this month up to today.
  format              pdf (default) or xlsx
  layout              day (default: one list, a line per day) or month (split by month)
  scope               self (default) or team (app admins: every employee of the company)
  download            1 = save as a file, else the PDF opens inline
The answer is the file itself; errors answer in the usual JSON format.
"""
from urllib.parse import quote

from odoo import http
from odoo.exceptions import UserError
from odoo.http import request

from .api_mech import _response, _json_api
from .api_employee import _current_employee, _to_bool
from .api_ess_common import _local_today, _parse_date
from .api_home import _is_app_admin


class MechReportController(http.Controller):

    @http.route(['/api/mech/reports/attendance', '/api/mech/reports/overtime'], type='http', auth='public',
                methods=['GET'], csrf=False, cors='*', save_session=False)
    @_json_api
    def time_report(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        kind = request.httprequest.path.rstrip('/').split('/')[-1]

        file_format = str(kw.get('format') or 'pdf').strip().lower()
        if file_format not in ('pdf', 'xlsx'):
            return _response(False, 400, {'message': "format must be pdf or xlsx"})

        today = _local_today(employee)
        raw_from = str(kw.get('date_from') or '').strip()
        raw_to = str(kw.get('date_to') or '').strip()
        if raw_from or raw_to:
            date_from, date_to = _parse_date(raw_from), _parse_date(raw_to)
            if not date_from or not date_to:
                return _response(False, 400, {'message': "Send both date_from and date_to in YYYY-MM-DD format"})
        else:
            date_from, date_to = today.replace(day=1), today

        layout = str(kw.get('layout') or 'day').strip().lower()
        if layout not in ('day', 'month'):
            return _response(False, 400, {'message': "layout must be day or month"})

        scope = str(kw.get('scope') or 'self').strip().lower()
        if scope not in ('self', 'team'):
            return _response(False, 400, {'message': "scope must be self or team"})
        employees = employee.sudo()
        if scope == 'team':
            if not _is_app_admin(employee):
                return _response(False, 403, {'message': "Only admins can download the team report."})
            employees = request.env['hr.employee'].sudo().search(
                [('company_id', '=', employee.company_id.id)])

        try:
            content, name, mimetype = request.env['mech.time.report'].sudo()._render(
                kind, file_format, employees, date_from, date_to, employee.company_id.sudo(), layout)
        except UserError as exc:
            return _response(False, 400, {'message': str(exc.args[0])})

        disposition = 'attachment' if file_format == 'xlsx' or _to_bool(kw.get('download')) else 'inline'
        return request.make_response(content, headers=[
            ('Content-Type', mimetype),
            ('Content-Length', str(len(content))),
            ('Content-Disposition', '%s; filename="%s"; filename*=UTF-8\'\'%s' % (disposition, name, quote(name))),
            ('Cache-Control', 'no-store'),
        ])

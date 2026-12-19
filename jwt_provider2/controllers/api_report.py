# -*- coding: utf-8 -*-
"""
Attendance and overtime report downloads and e-mail (employee Bearer token).

GET  /api/mech/reports/attendance?date_from=2026-11-01&date_to=2026-12-18&format=pdf
GET  /api/mech/reports/overtime?date_from=2026-11-01&date_to=2026-12-18&format=xlsx
POST /api/mech/reports/attendance/email   (new in 20.0.1.15.0)  same parameters, sent by e-mail
POST /api/mech/reports/overtime/email     (new in 20.0.1.15.0)

  date_from, date_to  YYYY-MM-DD, at most one year. Both left out = this month up to today.
  format              pdf (default) or xlsx
  layout              day (default: one list, a line per day) or month (split by month)
  scope               self (default) or team (app admins: every employee of the company)
  download            1 = save as a file, else the PDF opens inline (GET only)
  send_to             work (default) or private (e-mail only): the address saved on the employee's
                      profile. An address typed in the app is never used.
The GET answer is the file itself; errors answer in the usual JSON format.
The e-mail endpoints take the parameters in the JSON body (or the query string), queue the mail
with the report attached and answer {"message": ..., "sentTo": "a***@company.com", ...}.
At most 10 e-mails per employee per hour (shared with the payslip / statement e-mails).
"""
from urllib.parse import quote

from odoo import http
from odoo.exceptions import UserError
from odoo.http import request

from .api_mech import _response, _json_api, _body
from .api_employee import _current_employee, _to_bool, _input
from .api_ess_common import (_local_today, _parse_date, _employee_email, _email_rate_limited,
                             _mask_email, _send_document_email)
from .api_home import _is_app_admin


def _build_report(kind, employee, params):
    """Validate the parameters and render the report.

    Returns (content, name, mimetype, params_info, None) or (None, None, None, None, error_response).
    """
    fail = lambda code, message: (None, None, None, None, _response(False, code, {'message': message}))

    file_format = str(params.get('format') or 'pdf').strip().lower()
    if file_format not in ('pdf', 'xlsx'):
        return fail(400, "format must be pdf or xlsx")

    today = _local_today(employee)
    raw_from = str(params.get('date_from') or '').strip()
    raw_to = str(params.get('date_to') or '').strip()
    if raw_from or raw_to:
        date_from, date_to = _parse_date(raw_from), _parse_date(raw_to)
        if not date_from or not date_to:
            return fail(400, "Send both date_from and date_to in YYYY-MM-DD format")
    else:
        date_from, date_to = today.replace(day=1), today

    layout = str(params.get('layout') or 'day').strip().lower()
    if layout not in ('day', 'month'):
        return fail(400, "layout must be day or month")

    scope = str(params.get('scope') or 'self').strip().lower()
    if scope not in ('self', 'team'):
        return fail(400, "scope must be self or team")
    employees = employee.sudo()
    if scope == 'team':
        if not _is_app_admin(employee):
            return fail(403, "Only admins can download the team report.")
        employees = request.env['hr.employee'].sudo().search(
            [('company_id', '=', employee.company_id.id)])

    try:
        content, name, mimetype = request.env['mech.time.report'].sudo()._render(
            kind, file_format, employees, date_from, date_to, employee.company_id.sudo(), layout)
    except UserError as exc:
        return fail(400, str(exc.args[0]))
    info = {'kind': kind, 'format': file_format, 'dateFrom': date_from.isoformat(),
            'dateTo': date_to.isoformat(), 'layout': layout, 'scope': scope}
    return content, name, mimetype, info, None


class MechReportController(http.Controller):

    @http.route(['/api/mech/reports/attendance', '/api/mech/reports/overtime'], type='http', auth='public',
                methods=['GET'], csrf=False, cors='*', save_session=False)
    @_json_api
    def time_report(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        kind = request.httprequest.path.rstrip('/').split('/')[-1]

        content, name, mimetype, info, error = _build_report(kind, employee, kw)
        if error:
            return error

        disposition = 'attachment' if info['format'] == 'xlsx' or _to_bool(kw.get('download')) else 'inline'
        return request.make_response(content, headers=[
            ('Content-Type', mimetype),
            ('Content-Length', str(len(content))),
            ('Content-Disposition', '%s; filename="%s"; filename*=UTF-8\'\'%s' % (disposition, name, quote(name))),
            ('Cache-Control', 'no-store'),
        ])

    @http.route(['/api/mech/reports/attendance/email', '/api/mech/reports/overtime/email'], type='http',
                auth='public', methods=['POST'], csrf=False, cors='*', save_session=False)
    @_json_api
    def time_report_email(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        kind = request.httprequest.path.rstrip('/').split('/')[-2]

        body = _body()
        params = dict(kw)
        for key in ('date_from', 'date_to', 'format', 'layout', 'scope'):
            if body.get(key) not in (None, ''):
                params[key] = str(body[key])

        email, error = _employee_email(employee, _input(body, kw, 'send_to', 'sendTo'))
        if error:
            return error
        # rate limit first (rendering a report is the expensive part), like the statement e-mails
        error = _email_rate_limited(employee)
        if error:
            return error
        content, name, mimetype, info, error = _build_report(kind, employee, params)
        if error:
            return error

        label = "Attendance" if kind == 'attendance' else "Overtime"
        period = "%s to %s" % (info['dateFrom'], info['dateTo'])
        team = " (team)" if info['scope'] == 'team' else ""
        _send_document_email(
            employee, email, "%s report%s %s - %s" % (label, team, period, employee.name),
            "Please find attached your %s report%s for %s." % (label.lower(), team, period),
            [(name, content, mimetype)], 'hr.employee', employee.id)
        return _response(True, 200, {
            'message': "Your %s report has been sent to %s" % (label.lower(), _mask_email(email)),
            'sentTo': _mask_email(email),
            **info,
        })

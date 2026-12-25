# -*- coding: utf-8 -*-
"""
MechSculpt ESS - Overtime screen (logged-in employee, Bearer token)

GET  /api/mech/overtime/summary                   "Last 30 days" card + the requests of the period
                                                  ?days=30 | ?month=2026-11 | ?date_from=..&date_to=..
GET  /api/mech/overtime/requests                  "My requests", ?status=pending&page=1&limit=20 (+ same period filters)
GET  /api/mech/overtime/requests/<id>             one request
POST /api/mech/overtime/request                   "Request overtime" form
POST /api/mech/overtime/requests/<id>/withdraw    withdraw a request that is not approved yet
POST /api/mech/overtime/requests/<id>/update      change a draft / pending request, or send a rejected
                                                  one again with "resubmit": true (20.0.1.24.0)
App admins may send "employee_id" with a new request: it is that employee's and approved at once.
GET  /api/mech/overtime/tasks?job_id=12           tasks of a job for the form (optional field)
GET  /api/mech/overtime/statement/download        download icon on the card (PDF), same period filters
POST /api/mech/overtime/statement/email           send icon on the card (PDF by e-mail)

Requests are hr.overtime.request (paseo_ms_hrms). A request from the app is submitted at once
and is approved or refused by the company's Overtime Approver (Company > HRMS settings), alone
or through the monthly overtime list. Approval creates the overtime timesheet and the payslip
pays it (capped by the company's monthly OT limit).
"""
import logging
from datetime import datetime, timedelta

from dateutil.relativedelta import relativedelta

from odoo import http
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.http import request

from .api_mech import _response, _body, _json_api, _pagination, _page_info
from .api_employee import _current_employee, _input, _iso, _to_bool
from .api_home import _is_app_admin
from .api_ess_common import (
    _employee_header, _local_today, _to_local, _to_utc, _parse_date, _parse_hhmm, _hm_display,
    _round, _time_range_display, _day_display, _short_date, _render_pdf, _pdf_response,
    _employee_email, _email_rate_limited, _mask_email, _send_document_email)

_logger = logging.getLogger(__name__)

STATUS_BY_STATE = {'draft': 'draft', 'submitted': 'pending', 'approved': 'approved', 'refused': 'rejected'}
STATES_BY_STATUS = {'draft': ['draft'], 'pending': ['submitted'], 'approved': ['approved'], 'rejected': ['refused']}
# label, text colour, background colour (status pill + stopwatch icon)
STATUS_STYLE = {
    'draft':    ("Not submitted", '#6B7280', '#F3F4F6'),
    'pending':  ("Pending",       '#B45309', '#FEF3C7'),
    'approved': ("Approved",      '#15803D', '#DCFCE7'),
    'rejected': ("Rejected",      '#B91C1C', '#FEE2E2'),
}
DAY_TYPE_LABELS = {'normal': "Working day", 'sunday': "Sunday / rest day", 'public_holiday': "Public holiday"}
DEFAULT_DAYS = 30
MAX_HOURS = 16.0            # longest overtime one request may cover
DAYS_BACK = 62              # how far back overtime may be requested
DAYS_AHEAD = 31             # pre-approval: how far ahead overtime may be requested
REASON_MAX = 500
SITE_MAX = 128
PAYMENT_NOTE_PARAM = 'jwt_provider2.overtime_payment_note'
DEFAULT_PAYMENT_NOTE = "Approved overtime is paid with next month's salary"
STATEMENT_REPORT = 'jwt_provider2.action_report_mobile_statement'


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _field(record, name):
    return record[name] if name in record._fields else False


def _period(kw, today):
    '''
    (date_from, date_to, label, None) or (None, None, None, error_response).
    Default: the last 30 days up to today ("Last 30 days").
    '''
    month = str(kw.get('month') or '').strip()
    raw_from, raw_to = kw.get('date_from'), kw.get('date_to')
    if month:
        try:
            first = datetime.strptime(month, '%Y-%m').date()
        except ValueError:
            return None, None, None, _response(False, 400, {'message': "month must be YYYY-MM"})
        last = first + relativedelta(months=1, days=-1)
        return first, last, first.strftime('%B %Y'), None
    if raw_from or raw_to:
        date_from, date_to = _parse_date(raw_from), _parse_date(raw_to)
        if not date_from or not date_to:
            return None, None, None, _response(False, 400, {
                'message': "Send both date_from and date_to in YYYY-MM-DD format"})
        if date_from > date_to:
            return None, None, None, _response(False, 400, {'message': "date_from must not be after date_to"})
        if (date_to - date_from).days > 366:
            return None, None, None, _response(False, 400, {'message': "The period can be at most one year"})
        return date_from, date_to, '%s – %s' % (_short_date(date_from, today), _short_date(date_to, today)), None
    raw_days = str(kw.get('days') or DEFAULT_DAYS).strip()
    if not raw_days.isdigit() or not 1 <= int(raw_days) <= 366:
        return None, None, None, _response(False, 400, {'message': "days must be a number from 1 to 366"})
    days = int(raw_days)
    return today - timedelta(days=days - 1), today, "Last %d days" % days, None


def _ot_data(rec, employee, today):
    rec = rec.sudo()
    status = STATUS_BY_STATE.get(rec.state, rec.state)
    label, color, bg = STATUS_STYLE.get(status, (rec.state, '#6B7280', '#F3F4F6'))
    start, end = _to_local(employee, rec.start_datetime), _to_local(employee, rec.end_datetime)
    time_range = _time_range_display(start, end)
    site = _field(rec, 'site') or None
    refuse_reason = _field(rec, 'refuse_reason') or None
    job = rec.job_number
    detail = (refuse_reason if status == 'rejected' and refuse_reason else None) \
        or site or (job.display_name if job else None) or rec.reason or None
    approved = rec._hrms_paid_hours() if rec.state == 'approved' else 0.0
    monthly = rec.monthly_id
    return {
        'id': rec.id,
        'reference': rec.name,
        'date': rec.date.isoformat() if rec.date else None,
        'dateDisplay': _day_display(rec.date),
        'start': _iso(rec.start_datetime),
        'end': _iso(rec.end_datetime),
        'startTime': start.strftime('%H:%M') if start else None,
        'endTime': end.strftime('%H:%M') if end else None,
        'endsNextDay': bool(start and end and end.date() > start.date()),
        'timeRangeDisplay': time_range,
        'subtitle': ' · '.join(p for p in (time_range, detail) if p),
        'hours': _round(rec.hours),
        'hoursDisplay': _hm_display(rec.hours),
        'approvedHours': _round(approved),
        'approvedHoursDisplay': _hm_display(approved),
        'status': status,
        'statusLabel': label,
        'statusColor': color,
        'statusBackgroundColor': bg,
        'state': rec.state,
        'dayType': rec.day_type,
        'dayTypeLabel': DAY_TYPE_LABELS.get(rec.day_type, rec.day_type),
        'site': site,
        'reason': rec.reason or None,
        'refuseReason': refuse_reason,
        'job': {'id': job.id, 'name': job.display_name} if job else None,
        'task': {'id': rec.task_id.id, 'name': rec.task_id.display_name} if rec.task_id else None,
        'isRunning': rec.is_running,
        'source': rec.source,
        'monthlyList': {'id': monthly.id, 'name': monthly.name, 'state': monthly.state} if monthly else None,
        'canWithdraw': _can_withdraw(rec),
        'decision': _decision(rec),
        'createdAt': _iso(rec.create_date),
    }


def _decision(rec):
    '''Who approved or refused the request, None while nobody has.'''
    if rec.state not in ('approved', 'refused'):
        return None
    note = (_field(rec, 'refuse_reason') if rec.state == 'refused' else None) or None
    return {
        'byName': rec.mobile_decided_by or None,
        'on': _iso(rec.mobile_decided_on) if rec.mobile_decided_on else None,
        'note': note,
    }


def _can_withdraw(rec):
    return rec.state in ('draft', 'submitted') and (not rec.monthly_id or rec.monthly_id.state == 'draft')


def _totals(records):
    requested = sum(r.hours for r in records)
    approved = sum(r._hrms_paid_hours() for r in records if r.state == 'approved')
    pending = sum(r.hours for r in records if r.state in ('draft', 'submitted'))
    rejected = sum(r.hours for r in records if r.state == 'refused')
    return {
        'requestedHours': _round(requested), 'requestedDisplay': _hm_display(requested),
        'approvedHours': _round(approved), 'approvedDisplay': _hm_display(approved),
        'pendingHours': _round(pending), 'pendingDisplay': _hm_display(pending),
        'rejectedHours': _round(rejected), 'rejectedDisplay': _hm_display(rejected),
        'requestCount': len(records),
    }


def _approver(employee):
    '''
    Approver shown on the Overtime screens (7 Dec 2026 audit): the employee's reporting manager,
    {"id", "name", "role": "Reporting manager"}. Without a manager, the company's monthly OT
    approver (paseo_ms_hrms) with role "Overtime approver".
    "otApprover" is always the company's monthly OT approver, who approves the list in Odoo.
    '''
    emp = employee.sudo()
    ot_user = emp.company_id.hrms_ot_approver_id
    ot_approver = {'id': ot_user.id, 'name': ot_user.name} if ot_user else None
    manager = emp.parent_id
    if manager:
        return {'id': manager.id, 'employeeId': manager.id, 'name': manager.name,
                'role': "Reporting manager", 'jobTitle': manager.job_title or manager.job_id.name or None,
                'otApprover': ot_approver}
    if ot_user:
        return dict(ot_approver, role="Overtime approver", employeeId=None, jobTitle=None,
                    otApprover=ot_approver)
    return None


def _payment_note():
    return request.env['ir.config_parameter'].sudo().get_str(PAYMENT_NOTE_PARAM) or DEFAULT_PAYMENT_NOTE


def _period_domain(employee, date_from, date_to):
    return [('employee_id', '=', employee.id), ('date', '>=', date_from), ('date', '<=', date_to)]


def _find_ot(employee, ot_id):
    rec = request.env['hr.overtime.request'].sudo().search([
        ('id', '=', ot_id), ('employee_id', '=', employee.id)], limit=1)
    if not rec:
        return None, _response(False, 404, {'message': "Overtime request not found"})
    return rec, None


def _error_text(exc):
    return str(exc.args[0] if getattr(exc, 'args', None) else exc)


def _closed_month(employee, day):
    '''The monthly OT list of that month when it was already sent or approved.'''
    return request.env['hr.overtime.monthly'].sudo().search([
        ('company_id', '=', employee.company_id.id), ('month', '=', day.replace(day=1)),
        ('state', 'in', ('sent', 'approved'))], limit=1)


def _find_job(employee, job_ref):
    if job_ref in (None, '', False):
        return request.env['account.analytic.account'].sudo().browse(), None
    if not str(job_ref).strip().isdigit():
        return None, _response(False, 400, {'message': "job_id must be a number"})
    job = request.env['account.analytic.account'].sudo().browse(int(job_ref)).exists()
    if not job or (job.company_id and job.company_id != employee.company_id):
        return None, _response(False, 404, {'message': "Job not found"})
    return job, None


def _overtime_values(employee, date_value, start_value, end_value):
    '''
    The checks of the request form.
    Returns (day, start_local, end_local, None) or (None, None, None, error_response).
    '''
    fail = lambda status, message: (None, None, None, _response(False, status, {'message': message}))
    today = _local_today(employee)
    day = _parse_date(date_value)
    if not day:
        return fail(400, "date must be in YYYY-MM-DD format")
    hour_from, hour_to = _parse_hhmm(start_value), _parse_hhmm(end_value)
    if hour_from is None or hour_to is None:
        return fail(400, "start_time and end_time must be in HH:MM (24-hour) format")
    if hour_to == hour_from:
        return fail(400, "End time must be different from start time")
    if day < today - timedelta(days=DAYS_BACK):
        return fail(400, "Overtime older than %d days cannot be requested. Please contact HR" % DAYS_BACK)
    if day > today + timedelta(days=DAYS_AHEAD):
        return fail(400, "Overtime can be requested up to %d days ahead" % DAYS_AHEAD)

    start_local = datetime.combine(day, datetime.min.time()) + timedelta(hours=hour_from)
    end_day = day + timedelta(days=1) if hour_to < hour_from else day     # e.g. 22:00 - 01:30
    end_local = datetime.combine(end_day, datetime.min.time()) + timedelta(hours=hour_to)
    if (end_local - start_local).total_seconds() / 3600.0 > MAX_HOURS:
        return fail(400, "One overtime request can be at most %d hours" % MAX_HOURS)

    if _closed_month(employee, day):
        return fail(409, "The overtime list for %s is already closed. Please contact HR" % day.strftime('%B %Y'))
    return day, start_local, end_local, None


def _text_error(reason, site):
    if len(reason) > REASON_MAX:
        return _response(False, 400, {'message': "Reason can be at most %d characters" % REASON_MAX})
    if len(site) > SITE_MAX:
        return _response(False, 400, {'message': "Site can be at most %d characters" % SITE_MAX})
    return None


def _save_error(exc):
    text = _error_text(exc)
    conflict = isinstance(exc, ValidationError) and 'overlap' in text.lower()
    return _response(False, 409 if conflict else 400, {'message': text})


def _approve_at_once(rec, admin):
    '''A request an app admin makes for an employee needs no further approval.'''
    approver = rec.employee_id.sudo().company_id.hrms_ot_approver_id
    record = rec.with_context(mech_decided_by=admin.name)
    if approver:
        record = record.with_user(approver).sudo()
    if record.state == 'draft':
        record.action_submit()
    if record.state != 'approved':
        if hasattr(record, 'action_approve'):
            record.action_approve()
        else:
            record.write({'state': 'approved'})
    if record.state != 'approved':
        raise UserError("The overtime could not be approved. Please approve it in Odoo")


# ---------------------------------------------------------------------------
# statement (PDF)
# ---------------------------------------------------------------------------
def _ot_statement(employee, records, label, date_from, date_to, today):
    totals = _totals(records)
    rows = []
    for rec in records.sorted(lambda r: (r.start_datetime, r.id)):
        item = _ot_data(rec, employee, today)
        rows.append([item['dateDisplay'] or '', item['timeRangeDisplay'] or '', item['hoursDisplay'],
                     item['approvedHoursDisplay'] if item['status'] == 'approved' else '-',
                     item['dayTypeLabel'] or '', item['site'] or (item['job'] or {}).get('name') or '',
                     item['statusLabel']])
    approver = _approver(employee)
    notes = [_payment_note()]
    if approver:
        notes.append("Overtime approver: %s" % approver['name'])
    return {
        'title': "Overtime Statement",
        'subtitle': "%s (%s to %s)" % (label, date_from.strftime('%d %b %Y'), date_to.strftime('%d %b %Y')),
        'generated': today.strftime('%d %b %Y'),
        'employee': _employee_header(employee),
        'tiles': [
            {'label': "Requested", 'value': totals['requestedDisplay']},
            {'label': "Approved", 'value': totals['approvedDisplay']},
            {'label': "Pending", 'value': totals['pendingDisplay']},
            {'label': "Rejected", 'value': totals['rejectedDisplay']},
        ],
        'sections': [{
            'title': "Overtime requests",
            'headers': ["Date", "Time", "Hours", "Approved", "Day type", "Site / Job", "Status"],
            'align': ['l', 'l', 'r', 'r', 'l', 'l', 'l'],
            'rows': rows,
            'empty': "No overtime in this period",
        }],
        'notes': notes,
    }


# ---------------------------------------------------------------------------
# controller
# ---------------------------------------------------------------------------
class MechOvertimeController(http.Controller):

    # ---------------- card + list of the period -------------------------------
    @http.route('/api/mech/overtime/summary', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def overtime_summary(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        today = _local_today(employee)
        date_from, date_to, label, error = _period(kw, today)
        if error:
            return error
        records = request.env['hr.overtime.request'].sudo().search(
            _period_domain(employee, date_from, date_to), order='start_datetime desc, id desc')
        approver = _approver(employee)
        return _response(True, 200, {
            'message': "Overtime summary fetched successfully",
            'employee': _employee_header(employee),
            'period': {'label': label, 'dateFrom': date_from.isoformat(), 'dateTo': date_to.isoformat()},
            'summary': {**_totals(records), 'caption': "overtime requested"},
            'approver': approver,
            'approverLabel': ("Approver · %s" % approver['name']) if approver else None,
            'paymentNote': _payment_note(),
            'requests': [_ot_data(r, employee, today) for r in records[:100]],
            'count': min(len(records), 100),
            'hasMore': len(records) > 100,
            'rulesEndpoint': '/api/mech/app/privacy-policy',
        })

    @http.route('/api/mech/overtime/requests', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def overtime_requests(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        page, limit, offset, error = _pagination(kw)
        if error:
            return error
        today = _local_today(employee)
        status = str(kw.get('status') or 'all').strip().lower()
        if status not in ('all',) + tuple(STATES_BY_STATUS):
            return _response(False, 400, {'message': "status must be all, draft, pending, approved or rejected"})

        domain = [('employee_id', '=', employee.id)]
        period = None
        if any(kw.get(k) for k in ('days', 'month', 'date_from', 'date_to')):
            date_from, date_to, label, error = _period(kw, today)
            if error:
                return error
            domain = _period_domain(employee, date_from, date_to)
            period = {'label': label, 'dateFrom': date_from.isoformat(), 'dateTo': date_to.isoformat()}
        if status != 'all':
            domain.append(('state', 'in', STATES_BY_STATUS[status]))
        OT = request.env['hr.overtime.request'].sudo()
        total = OT.search_count(domain)
        records = OT.search(domain, offset=offset, limit=limit, order='start_datetime desc, id desc')
        return _response(True, 200, {
            'requests': [_ot_data(r, employee, today) for r in records],
            'count': len(records),
            'pagination': _page_info(page, limit, total),
            'status': status,
            'period': period,
        })

    @http.route('/api/mech/overtime/requests/<int:ot_id>', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def overtime_request_detail(self, ot_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        rec, error = _find_ot(employee, ot_id)
        if error:
            return error
        return _response(True, 200, {
            'message': "Overtime request fetched successfully",
            'request': _ot_data(rec, employee, _local_today(employee)),
            'approver': _approver(employee),
        })

    # ---------------- request overtime -----------------------------------------
    @http.route('/api/mech/overtime/request', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def overtime_create(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        body = _body()

        # app admins may enter overtime for an employee of their company
        admin = None
        target_ref = _input(body, kw, 'employee_id', 'employeeId')
        if target_ref is not None:
            if not _is_app_admin(employee):
                return _response(False, 403, {'message': "Only admins can request overtime for an employee"})
            if not str(target_ref).strip().isdigit():
                return _response(False, 400, {'message': "employee_id must be a number"})
            target = request.env['hr.employee'].sudo().search(
                [('id', '=', int(str(target_ref).strip())), ('company_id', '=', employee.company_id.id)], limit=1)
            if not target:
                return _response(False, 404, {'message': "Employee not found"})
            if target != employee:          # own overtime still goes to the approver
                admin, employee = employee, target
        today = _local_today(employee)

        day, start_local, end_local, error = _overtime_values(
            employee, _input(body, kw, 'date'), _input(body, kw, 'start_time', 'startTime'),
            _input(body, kw, 'end_time', 'endTime'))
        if error:
            return error
        reason = str(_input(body, kw, 'reason', 'work_done', 'description') or '').strip()
        site = str(_input(body, kw, 'site', 'location') or '').strip()
        error = _text_error(reason, site)
        if error:
            return error

        job, error = _find_job(employee, _input(body, kw, 'job_id', 'jobId'))
        if error:
            return error
        task = request.env['project.task'].sudo().browse()
        task_ref = _input(body, kw, 'task_id', 'taskId')
        if task_ref not in (None, ''):
            if not str(task_ref).strip().isdigit():
                return _response(False, 400, {'message': "task_id must be a number"})
            task = task.browse(int(task_ref)).exists()
            if not task or (job and task.project_id.account_id != job):
                return _response(False, 404, {'message': "Task not found for this job"})
            if not job:
                job = task.project_id.account_id

        submit = _input(body, kw, 'submit')
        submit = True if submit is None else _to_bool(submit)
        vals = {
            'employee_id': employee.id,
            'start_datetime': _to_utc(employee, start_local),
            'end_datetime': _to_utc(employee, end_local),
            'reason': reason or False,
            'job_number': job.id or False,
            'task_id': task.id or False,
            'source': 'app',
        }
        OT = request.env['hr.overtime.request'].sudo()
        if admin:
            OT = OT.with_context(mech_no_approver_mail=True)
        if 'site' in OT._fields:
            vals['site'] = site or False
        elif site:
            vals['reason'] = ' · '.join(p for p in (site, reason) if p)
        try:
            with request.env.cr.savepoint():
                rec = OT.create(vals)
                if admin:
                    _approve_at_once(rec, admin)
                elif submit:
                    rec.action_submit()
                rec.message_post(body="Requested from the mobile app by %s" % (admin or employee).name,
                                 subtype_xmlid='mail.mt_note')
        except (ValidationError, UserError, AccessError) as exc:
            return _save_error(exc)

        _logger.info("Overtime request from app: %s (id %s) %s %s-%s -> %s",
                     employee.name, employee.id, day, start_local.time(), end_local.time(), rec.name)
        if admin:
            message = "Overtime for %s has been added and approved" % employee.name
        elif submit:
            message = "Your overtime request has been sent for approval"
        else:
            message = "Your overtime has been saved as a draft"
        return _response(True, 200, {
            'message': message,
            'request': _ot_data(rec, employee, today),
            'approver': _approver(employee),
        })

    # ---------------- change / send again ---------------------------------------
    @http.route('/api/mech/overtime/requests/<int:ot_id>/update', type='http', auth='public',
                methods=['POST'], csrf=False, cors='*', save_session=False)
    @_json_api
    def overtime_update(self, ot_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        rec, error = _find_ot(employee, ot_id)
        if error:
            return error
        body = _body()
        sent = {**kw, **body}
        resubmit = _to_bool(sent.get('resubmit'))
        fail = lambda message: _response(False, 409, {'message': message})
        if rec.state == 'approved':
            return fail("This overtime is already approved and cannot be changed")
        if rec.state == 'refused' and not resubmit:
            return fail("This overtime was rejected. Use Edit & resubmit")
        if rec.state not in ('draft', 'submitted', 'refused'):
            return fail("This overtime can no longer be changed")
        if (rec.monthly_id and rec.monthly_id.state != 'draft') or (rec.date and _closed_month(employee, rec.date)):
            return fail("The overtime list for this month is already closed. Please contact HR")

        def value(current, *names):
            for name in names:
                if name in sent:
                    return sent[name]
            return current

        start_now, end_now = _to_local(employee, rec.start_datetime), _to_local(employee, rec.end_datetime)
        day, start_local, end_local, error = _overtime_values(
            employee, value(rec.date.isoformat(), 'date'),
            value(start_now.strftime('%H:%M'), 'start_time', 'startTime'),
            value(end_now.strftime('%H:%M'), 'end_time', 'endTime'))
        if error:
            return error
        has_site = 'site' in rec._fields
        reason = str(value(rec.reason, 'reason', 'work_done', 'description') or '').strip()
        site = str(value(rec.site if has_site else '', 'site', 'location') or '').strip()
        error = _text_error(reason, site)
        if error:
            return error

        vals = {}
        if any(k in sent for k in ('date', 'start_time', 'startTime', 'end_time', 'endTime')):
            vals.update(start_datetime=_to_utc(employee, start_local), end_datetime=_to_utc(employee, end_local))
        if any(k in sent for k in ('reason', 'work_done', 'description')):
            vals['reason'] = reason or False
        if any(k in sent for k in ('site', 'location')):
            if has_site:
                vals['site'] = site or False
            elif site:
                vals['reason'] = ' · '.join(p for p in (site, reason) if p)
        if 'job_id' in sent or 'jobId' in sent:
            job, error = _find_job(employee, value(None, 'job_id', 'jobId'))
            if error:
                return error
            vals['job_number'] = job.id or False
            if rec.task_id and job and rec.task_id.project_id.account_id != job:
                vals['task_id'] = False
        try:
            with request.env.cr.savepoint():
                if rec.state == 'refused':
                    back = {'state': 'draft'}
                    if 'refuse_reason' in rec._fields:
                        back['refuse_reason'] = False
                    rec.write(back)
                if vals:
                    rec.write(vals)
                if resubmit and rec.state == 'draft':
                    rec.action_submit()
                    rec._mech_mail_approver()       # tell the approver it is back
                rec.message_post(body="Changed from the mobile app by %s" % employee.name,
                                 subtype_xmlid='mail.mt_note')
        except (ValidationError, UserError, AccessError) as exc:
            return _save_error(exc)
        return _response(True, 200, {
            'message': ("Your overtime request has been sent for approval" if resubmit
                        else "Your overtime request has been updated"),
            'request': _ot_data(rec, employee, _local_today(employee)),
            'approver': _approver(employee),
        })

    # ---------------- withdraw --------------------------------------------------
    @http.route('/api/mech/overtime/requests/<int:ot_id>/withdraw', type='http', auth='public',
                methods=['POST'], csrf=False, cors='*', save_session=False)
    @_json_api
    def overtime_withdraw(self, ot_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        rec, error = _find_ot(employee, ot_id)
        if error:
            return error
        if not _can_withdraw(rec):
            return _response(False, 409, {
                'message': "This overtime can no longer be withdrawn (already approved, refused or "
                           "in the monthly list). Please contact HR"})
        reference = rec.name
        try:
            with request.env.cr.savepoint():
                rec.sudo().unlink()
        except (UserError, ValidationError, AccessError) as exc:
            return _response(False, 400, {'message': _error_text(exc)})
        _logger.info("Overtime %s withdrawn from app by %s (id %s)", reference, employee.name, employee.id)
        return _response(True, 200, {
            'message': "Your overtime request has been withdrawn",
            'id': ot_id,
            'reference': reference,
        })

    # ---------------- tasks of a job (optional form field) -----------------------
    @http.route('/api/mech/overtime/tasks', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def overtime_tasks(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        job, error = _find_job(employee, kw.get('job_id'))
        if error:
            return error
        if not job:
            return _response(False, 400, {'message': "job_id is required"})
        page, limit, offset, error = _pagination(kw)
        if error:
            return error
        domain = [('project_id.account_id', '=', job.id), ('allow_timesheets', '=', True)]
        q = str(kw.get('q') or '').strip()
        if q:
            domain.append(('name', 'ilike', q))
        Task = request.env['project.task'].sudo()
        total = Task.search_count(domain)
        tasks = Task.search(domain, offset=offset, limit=limit, order='priority desc, sequence, id desc')
        return _response(True, 200, {
            'tasks': [{'id': t.id, 'name': t.name, 'project': t.project_id.name,
                       'stage': t.stage_id.name or None} for t in tasks],
            'count': len(tasks),
            'pagination': _page_info(page, limit, total),
            'job': {'id': job.id, 'name': job.display_name},
        })

    # ---------------- statement (download / e-mail icons) -----------------------
    def _statement_pdf(self, employee, kw):
        today = _local_today(employee)
        date_from, date_to, label, error = _period(kw, today)
        if error:
            return None, None, error
        records = request.env['hr.overtime.request'].sudo().search(
            _period_domain(employee, date_from, date_to), order='start_datetime, id')
        data = {'statement': _ot_statement(employee, records, label, date_from, date_to, today)}
        pdf, _report = _render_pdf([STATEMENT_REPORT], employee.ids, data=data)
        if not pdf:
            return None, None, _response(False, 503, {
                'message': "The overtime statement is not available. Please contact HR"})
        name = 'Overtime-%s-to-%s-%s' % (date_from.isoformat(), date_to.isoformat(), employee.name)
        return pdf, name, None

    @http.route('/api/mech/overtime/statement/download', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def overtime_statement_download(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        pdf, name, error = self._statement_pdf(employee, kw)
        if error:
            return error
        return _pdf_response(pdf, name, download=_to_bool(kw.get('download')))

    @http.route('/api/mech/overtime/statement/email', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def overtime_statement_email(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        body = _body()
        params = dict(kw)
        for key in ('days', 'month', 'date_from', 'date_to'):
            if body.get(key) not in (None, ''):
                params[key] = str(body[key])
        email, error = _employee_email(employee, _input(body, kw, 'send_to', 'sendTo'))
        if error:
            return error
        error = _email_rate_limited(employee)
        if error:
            return error
        pdf, name, error = self._statement_pdf(employee, params)
        if error:
            return error
        _send_document_email(employee, email, "Overtime statement - %s" % employee.name,
                             "Please find attached your overtime statement.",
                             [(name + '.pdf', pdf)], 'hr.employee', employee.id)
        return _response(True, 200, {
            'message': "Your overtime statement has been sent to %s" % _mask_email(email),
            'sentTo': _mask_email(email),
        })

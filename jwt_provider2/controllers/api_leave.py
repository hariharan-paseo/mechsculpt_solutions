# -*- coding: utf-8 -*-
"""
MechSculpt ESS - Leave screen (logged-in employee, Bearer token)

GET  /api/mech/leave/balance                        balance card: "23 days available", one tile per time type
GET  /api/mech/leave/types                          time types for the Apply leave form (+ rules, balance)
POST /api/mech/leave/preview                        duration ("2 days") and balance after, before submitting
POST /api/mech/leave/apply                          submit a leave request (JSON or multipart, with documents)
GET  /api/mech/leave/requests                       "My requests" list, ?status=pending&year=2026&page=1&limit=20
GET  /api/mech/leave/requests/<id>                  one request with its documents and approvers
POST /api/mech/leave/requests/<id>/withdraw         "Withdraw request" (pending requests only)
GET  /api/mech/leave/requests/<id>/attachment/<att> open / download a supporting document
GET  /api/mech/leave/statement/download             download icon on the balance card (PDF), ?year=2026
POST /api/mech/leave/statement/email                send icon on the balance card (PDF by e-mail)

Odoo 20: time types are hr.work.entry.type (time_off_selectable), requests are hr.leave.
Requests from the app are never approved automatically: they wait for the approver set on the
time type (see models/hr_leave.py), exactly like a request made by the employee in Odoo.
"""
import logging
from collections import defaultdict
from datetime import date, timedelta

from odoo import Command, http
from odoo.exceptions import UserError, ValidationError
from odoo.http import request

from .api_mech import _response, _body, _json_api, _pagination, _page_info
from .api_employee import _current_employee, _input, _iso, _to_bool, REASON_MAX_LENGTH
from .api_crm import _read_attachments
from .api_ess_common import (
    ODOO_COLORS, _employee_header, _local_today, _parse_date, _parse_hhmm, _float_hhmm,
    _short_date, _date_range_display, _render_pdf, _pdf_response, _employee_email,
    _email_rate_limited, _mask_email, _send_document_email, _int_param)

_logger = logging.getLogger(__name__)

STATUS_BY_STATE = {
    'confirm': 'pending', 'validate1': 'pending', 'validate': 'approved',
    'refuse': 'rejected', 'cancel': 'cancelled',
}
STATES_BY_STATUS = {
    'pending': ['confirm', 'validate1'], 'approved': ['validate'],
    'rejected': ['refuse'], 'cancelled': ['cancel'],
}
# label, text colour, background colour (the status pill)
STATUS_STYLE = {
    'pending':   ("Pending",   '#B45309', '#FEF3C7'),
    'approved':  ("Approved",  '#15803D', '#DCFCE7'),
    'rejected':  ("Rejected",  '#B91C1C', '#FEE2E2'),
    'cancelled': ("Withdrawn", '#6B7280', '#F3F4F6'),
}
DURATIONS = ('full', 'am', 'pm', 'specific')
DAYS_BACK = 90           # how far back a leave may start
DAYS_AHEAD = 366         # how far ahead a leave may start
STATEMENT_REPORT = 'jwt_provider2.action_report_mobile_statement'


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _num(value):
    '''6.0 -> 6, 5.5 -> 5.5 (JSON number), keeps 2 decimals at most.'''
    value = round(value or 0.0, 2)
    return int(value) if value == int(value) else value


def _icon_key(work_entry_type):
    '''A stable key the app maps to an icon: casual, sick, earned, comp_off, parental, unpaid, other.'''
    text = ' %s %s ' % ((work_entry_type.name or '').lower(), (work_entry_type.code or '').lower())
    text = text.replace('-', ' ').replace('_', ' ')
    rules = [
        ('sick', ('sick', 'medical')),
        ('comp_off', ('comp off', 'compoff', 'compensat')),
        ('casual', ('casual',)),
        ('earned', ('earned', 'privilege', 'annual', ' el ', ' pl ')),
        ('parental', ('maternity', 'paternity', 'parental')),
        ('unpaid', ('unpaid', 'loss of pay', ' lop ', 'without pay')),
    ]
    for key, words in rules:
        if any(word in text for word in words):
            return key
    return 'other'


def _type_info(work_entry_type):
    return {
        'id': work_entry_type.id,
        'name': work_entry_type.name,
        'code': work_entry_type.code or None,
        'iconKey': _icon_key(work_entry_type),
        'color': work_entry_type.color or 0,
        'colorHex': ODOO_COLORS.get(work_entry_type.color or 0, ODOO_COLORS[0]),
    }


def _allowed_types(employee):
    '''Time types the employee may request, as in the Odoo time off form (company country rule).'''
    Type = request.env['hr.work.entry.type'].sudo()
    country = employee.company_id.country_id
    if country and Type.search_count([('country_id', '=', country.id)], limit=1):
        country_domain = [('country_id', '=', country.id)]
    else:
        country_domain = [('country_id', '=', False)]
    return Type.search([('time_off_selectable', '=', True)] + country_domain, order='sequence, id')


def _hours_per_day(employee, day):
    hours = employee._get_hours_per_day(day) if employee else 0
    if not hours or hours >= 24:          # flexible schedule
        hours = employee.resource_calendar_id.hours_per_day or 8.0
    return hours


def _allocation_data(employee, types, target_date):
    '''{type: info dict from hr.work.entry.type.get_allocation_data()}'''
    if not types:
        return {}
    rows = types.get_allocation_data(employee, target_date)[employee]
    Type = request.env['hr.work.entry.type'].sudo()
    return {Type.browse(row[3]): row[1] for row in rows}


def _balance_tile(work_entry_type, info, hours_per_day):
    unit = 'hour' if work_entry_type.unit_of_measure == 'hour' else 'day'
    total = info.get('max_leaves', 0.0)
    left = info.get('virtual_remaining_leaves', 0.0)
    used = info.get('virtual_leaves_taken', 0.0)
    to_days = (lambda v: v) if unit == 'day' else (lambda v: (v or 0.0) / hours_per_day)
    return {
        **_type_info(work_entry_type),
        'unit': unit,
        'total': _num(total),
        'used': _num(used),                                   # approved + pending
        'left': _num(left),                                   # what the employee can still request
        'approvedUsed': _num(info.get('leaves_taken')),
        'pending': _num(info.get('leaves_requested')),
        'leftApprovedOnly': _num(info.get('remaining_leaves')),
        'leftPercent': _num(max(min(left / total * 100.0, 100.0), 0.0)) if total else 0,
        'display': '%s / %s %s' % (_num(left), _num(total), 'left' if unit == 'day' else 'h left'),
        'leftDays': _num(to_days(left)),
        'totalDays': _num(to_days(total)),
        'usedDays': _num(to_days(used)),
        'expiresOn': info.get('closest_allocation_expire') or None,
        'expiringAmount': _num(info.get('closest_allocation_remaining')) or None,
        'allowsNegative': bool(info.get('allows_negative')),
    }


def _balance(employee, today):
    types = _allowed_types(employee).filtered(lambda t: t.requires_allocation)
    data = _allocation_data(employee, types, today)
    hours_per_day = _hours_per_day(employee, today)
    tiles = [_balance_tile(t, data[t], hours_per_day) for t in types
             if t in data and data[t].get('max_leaves') and not t.hide_on_dashboard]
    available = sum(t['leftDays'] for t in tiles)
    used = sum(t['usedDays'] for t in tiles)
    total = sum(t['totalDays'] for t in tiles)
    return {
        'availableDays': _num(available),
        'usedDays': _num(used),
        'totalDays': _num(total),
        'availableLabel': "day available" if _num(available) == 1 else "days available",
        'usedLabel': "%s of %s used this year" % (_num(used), _num(total)),
        'hoursPerDay': _num(hours_per_day),
        'types': tiles,
    }


def _duration_text(request_unit, request_duration, days, hours):
    """"2 days", "1 day", "Half day", "3 hours", "2h 30m"."""
    if request_unit == 'hour' and request_duration == 'specific':
        h, m = divmod(int(round((hours or 0.0) * 60)), 60)
        return '%dh %02dm' % (h, m) if m else ('%d hour' % h if h == 1 else '%d hours' % h)
    days = _num(days)
    if days == 0.5:
        return "Half day"
    return '%s day' % days if days == 1 else '%s days' % days


def _duration_display(leave):
    return _duration_text(leave.work_entry_type_id.request_unit, leave.request_duration,
                          leave.number_of_days, leave.number_of_hours)


def _leave_reason(leave):
    leave = leave.sudo()
    return leave.private_name or leave.notes or None


def _leave_attachments(leave):
    return request.env['ir.attachment'].sudo().search([
        ('res_model', '=', 'hr.leave'), ('res_id', '=', leave.id), ('res_field', '=', False)], order='id')


def _can_withdraw(leave):
    return leave.state in ('confirm', 'validate1')


def _leave_data(leave, today, detail=False):
    leave = leave.sudo()
    status = STATUS_BY_STATE.get(leave.state, leave.state)
    label, color, bg = STATUS_STYLE.get(status, (leave.state, '#6B7280', '#F3F4F6'))
    first, last = leave.request_date_from, leave.request_date_to or leave.request_date_from
    applied = leave.create_date.date() if leave.create_date else None
    duration = _duration_display(leave)
    reason = _leave_reason(leave)
    data = {
        'id': leave.id,
        'type': _type_info(leave.work_entry_type_id),
        'status': status,
        'statusLabel': label,
        'statusColor': color,
        'statusBackgroundColor': bg,
        'state': leave.state,
        'dateFrom': first.isoformat() if first else None,
        'dateTo': last.isoformat() if last else None,
        'requestDuration': leave.request_duration,             # full, am, pm, specific
        'hourFrom': _float_hhmm(leave.request_hour_from) if leave.request_duration == 'specific' else None,
        'hourTo': _float_hhmm(leave.request_hour_to) if leave.request_duration == 'specific' else None,
        'numberOfDays': _num(leave.number_of_days),
        'numberOfHours': _num(leave.number_of_hours),
        'durationDisplay': duration,
        'dateRangeDisplay': _date_range_display(first, last, today),
        'title': '%s · %s' % (_date_range_display(first, last, today), duration),
        'reason': reason,
        'appliedOn': applied.isoformat() if applied else None,
        'appliedDisplay': ("Applied %s" % _short_date(applied, today)) if applied else None,
        'subtitle': ' · '.join(p for p in (reason, ("Applied %s" % _short_date(applied, today)) if applied else None) if p),
        'canWithdraw': _can_withdraw(leave),
        'attachmentCount': len(_leave_attachments(leave)),
        'createdAt': _iso(leave.create_date),
    }
    if detail:
        data.update({
            'approver': leave.employee_id.leave_manager_id.name or None,
            'validationType': leave.validation_type,       # no_validation, hr, manager, both
            'firstApprovedBy': leave.first_approver_id.name or None,
            'secondApprovedBy': leave.second_approver_id.name or None,
            'updatedAt': _iso(leave.write_date),
            'attachments': [{
                'id': att.id, 'name': att.name, 'mimetype': att.mimetype, 'size': att.file_size,
                'url': '/api/mech/leave/requests/%d/attachment/%d' % (leave.id, att.id),
            } for att in _leave_attachments(leave)],
        })
    return data


def _find_leave(employee, leave_id):
    leave = request.env['hr.leave'].sudo().search([
        ('id', '=', leave_id), ('employee_id', '=', employee.id)], limit=1)
    if not leave:
        return None, _response(False, 404, {'message': "Leave request not found"})
    return leave, None


def _error_text(exc):
    return str(exc.args[0] if getattr(exc, 'args', None) else exc)


# ---------------------------------------------------------------------------
# reading the Apply leave form
# ---------------------------------------------------------------------------
def _read_leave_form(employee, body, kw, today):
    '''
    Validate the Apply leave / preview body.

    Returns (vals, work_entry_type, None) or (None, None, error_response).
    '''
    type_ref = str(_input(body, kw, 'leave_type_id', 'leaveTypeId', 'type_id', 'work_entry_type_id') or '').strip()
    if not type_ref:
        return None, None, _response(False, 400, {'message': "Please select the leave type"})
    if not type_ref.isdigit():
        return None, None, _response(False, 400, {'message': "leave_type_id must be a number"})
    work_entry_type = _allowed_types(employee).filtered(lambda t: t.id == int(type_ref))
    if not work_entry_type:
        return None, None, _response(False, 404, {'message': "Leave type not found"})

    date_from = _parse_date(_input(body, kw, 'date_from', 'dateFrom', 'from_date'))
    if not date_from:
        return None, None, _response(False, 400, {'message': "date_from must be in YYYY-MM-DD format"})
    raw_to = _input(body, kw, 'date_to', 'dateTo', 'to_date')
    date_to = _parse_date(raw_to) if raw_to else date_from
    if not date_to:
        return None, None, _response(False, 400, {'message': "date_to must be in YYYY-MM-DD format"})
    if date_to < date_from:
        return None, None, _response(False, 400, {'message': "The end date cannot be before the start date"})
    if date_from < today - timedelta(days=DAYS_BACK):
        return None, None, _response(False, 400, {
            'message': "Leave can start at most %d days in the past. Please contact HR" % DAYS_BACK})
    if date_from > today + timedelta(days=DAYS_AHEAD):
        return None, None, _response(False, 400, {'message': "Leave can be applied up to one year ahead"})

    unit = work_entry_type.request_unit            # day, half_day, hour
    duration = str(_input(body, kw, 'duration', 'request_duration', 'requestDuration') or '').strip().lower()
    duration = {'half_day_am': 'am', 'morning': 'am', 'first_half': 'am',
                'half_day_pm': 'pm', 'afternoon': 'pm', 'second_half': 'pm',
                'hours': 'specific', 'custom': 'specific'}.get(duration, duration) or 'full'
    if duration not in DURATIONS:
        return None, None, _response(False, 400, {'message': "duration must be full, am, pm or specific"})
    allowed = {'day': ['full'], 'half_day': ['full', 'am', 'pm'],
               'hour': ['full', 'am', 'pm', 'specific']}.get(unit, ['full'])
    if date_from != date_to:
        allowed = ['full']
    if duration not in allowed:
        return None, None, _response(False, 400, {
            'message': "%s can only be taken as: %s" % (work_entry_type.name, ', '.join(allowed))})

    reason = str(_input(body, kw, 'reason', 'description', 'notes') or '').strip()
    if len(reason) > REASON_MAX_LENGTH:
        return None, None, _response(False, 400, {
            'message': "Reason can be at most %d characters" % REASON_MAX_LENGTH})

    vals = {
        'employee_id': employee.id,
        'work_entry_type_id': work_entry_type.id,
        'request_date_from': date_from,
        'request_date_to': date_to,
        'request_duration': duration,
        'private_name': reason or False,
    }
    if unit == 'half_day':
        vals['request_date_from_period'] = 'am' if duration in ('full', 'am') else 'pm'
        vals['request_date_to_period'] = 'pm' if duration in ('full', 'pm') else 'am'
    elif unit == 'hour':
        if duration == 'specific':
            hour_from = _parse_hhmm(_input(body, kw, 'start_time', 'startTime', 'hour_from'))
            hour_to = _parse_hhmm(_input(body, kw, 'end_time', 'endTime', 'hour_to'))
            if hour_from is None or hour_to is None:
                return None, None, _response(False, 400, {
                    'message': "start_time and end_time must be in HH:MM (24-hour) format"})
            if hour_to <= hour_from:
                return None, None, _response(False, 400, {'message': "End time must be after start time"})
            vals.update(request_hour_from=hour_from, request_hour_to=hour_to)
        else:
            # same hours as the Odoo form would fill in (full day / morning / afternoon of the schedule)
            draft = request.env['hr.leave'].sudo().new(vals)
            draft._apply_request_duration()
            vals.update(request_hour_from=draft.request_hour_from, request_hour_to=draft.request_hour_to)
    return vals, work_entry_type, None


def _draft_leave(vals):
    return request.env['hr.leave'].sudo().with_context(mech_mobile_leave=True).new(vals)


def _preview_data(employee, vals, work_entry_type, today):
    draft = _draft_leave(vals)
    days, hours = draft.number_of_days, draft.number_of_hours
    warnings = []
    blocking = []
    if draft.dashboard_warning_message:
        blocking.append(draft.dashboard_warning_message)
    if draft.has_mandatory_day:
        blocking.append("You cannot take leave on a mandatory working day")
    if not days and not hours:
        blocking.append("The selected dates have no working hours in your schedule (week off or holiday)")

    balance = None
    if work_entry_type.requires_allocation:
        info = _allocation_data(employee, work_entry_type, vals['request_date_from']).get(work_entry_type) or {}
        unit = 'hour' if work_entry_type.unit_of_measure == 'hour' else 'day'
        requested = hours if unit == 'hour' else days
        available = info.get('virtual_remaining_leaves', 0.0)
        after = available - requested
        limit = -(work_entry_type.max_allowed_negative or 0) if work_entry_type.allows_negative else 0
        balance = {
            'unit': unit,
            'total': _num(info.get('max_leaves')),
            'available': _num(available),
            'requested': _num(requested),
            'after': _num(after),
            'display': '%s %s left after this request' % (_num(after), 'day(s)' if unit == 'day' else 'hour(s)'),
        }
        if not info.get('max_leaves'):
            blocking.append("You have no %s allocated. Please contact HR" % work_entry_type.name)
        elif after < limit:
            blocking.append("Not enough %s balance: %s available, %s requested"
                            % (work_entry_type.name, _num(available), _num(requested)))
    if work_entry_type.support_document:
        warnings.append("%s needs a supporting document (e.g. medical certificate)" % work_entry_type.name)

    return {
        'type': _type_info(work_entry_type),
        'dateFrom': vals['request_date_from'].isoformat(),
        'dateTo': vals['request_date_to'].isoformat(),
        'requestDuration': vals['request_duration'],
        'numberOfDays': _num(days),
        'numberOfHours': _num(hours),
        'durationDisplay': _duration_text(work_entry_type.request_unit, vals['request_duration'], days, hours),
        'dateRangeDisplay': _date_range_display(vals['request_date_from'], vals['request_date_to'], today),
        'balance': balance,
        'supportDocumentRequired': bool(work_entry_type.support_document),
        'warnings': warnings,
        'errors': blocking,
        'canSubmit': not blocking,
    }


# ---------------------------------------------------------------------------
# statement (PDF)
# ---------------------------------------------------------------------------
def _statement_year(kw, today):
    year, error = _int_param(kw, 'year', today.year)
    if error:
        return None, error
    if not 2000 <= year <= today.year + 1:
        return None, _response(False, 400, {'message': "year must be a 4 digit year"})
    return year, None


def _leave_statement(employee, year, today):
    header = _employee_header(employee)
    target = min(today, date(year, 12, 31)) if year <= today.year else date(year, 1, 1)
    balance = _balance(employee, target)
    leaves = request.env['hr.leave'].sudo().search([
        ('employee_id', '=', employee.id), ('source_leave_id', '=', False),
        ('request_date_from', '<=', date(year, 12, 31)), ('request_date_to', '>=', date(year, 1, 1)),
    ], order='request_date_from, id')
    rows = []
    for leave in leaves:
        item = _leave_data(leave, today)
        applied = leave.create_date.date() if leave.create_date else None
        rows.append([item['type']['name'], item['dateRangeDisplay'], item['durationDisplay'],
                     item['reason'] or '', _short_date(applied, today) or '', item['statusLabel']])
    return {
        'title': "Leave Statement",
        'subtitle': "Calendar year %d" % year,
        'generated': today.strftime('%d %b %Y'),
        'employee': header,
        'tiles': [
            {'label': "Available", 'value': "%s days" % balance['availableDays']},
            {'label': "Used", 'value': "%s days" % balance['usedDays']},
            {'label': "Allocated", 'value': "%s days" % balance['totalDays']},
        ],
        'sections': [
            {'title': "Leave balance",
             'headers': ["Leave type", "Allocated", "Used", "Pending", "Left"],
             'align': ['l', 'r', 'r', 'r', 'r'],
             'rows': [[t['name'], '%s %s' % (t['total'], t['unit']), '%s' % t['used'], '%s' % t['pending'],
                       '%s' % t['left']] for t in balance['types']],
             'empty': "No leave allocated"},
            {'title': "Leave requests",
             'headers': ["Type", "Dates", "Duration", "Reason", "Applied", "Status"],
             'align': ['l', 'l', 'l', 'l', 'l', 'l'],
             'rows': rows,
             'empty': "No leave requests in %d" % year},
        ],
        'notes': ["Used includes requests waiting for approval."],
    }


# ---------------------------------------------------------------------------
# controller
# ---------------------------------------------------------------------------
class MechLeaveController(http.Controller):

    # ---------------- balance card ------------------------------------------
    @http.route('/api/mech/leave/balance', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def leave_balance(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        today = _local_today(employee)
        target = today
        if kw.get('date'):
            target = _parse_date(kw.get('date'))
            if not target:
                return _response(False, 400, {'message': "date must be in YYYY-MM-DD format"})
        return _response(True, 200, {
            'message': "Leave balance fetched successfully",
            'employee': _employee_header(employee),
            'today': today.isoformat(),
            'date': target.isoformat(),
            **_balance(employee, target),
        })

    # ---------------- types for the Apply leave form -------------------------
    @http.route('/api/mech/leave/types', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def leave_types(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        today = _local_today(employee)
        date_from = _parse_date(kw.get('date_from')) if kw.get('date_from') else today
        date_to = _parse_date(kw.get('date_to')) if kw.get('date_to') else date_from
        if not date_from or not date_to:
            return _response(False, 400, {'message': "date_from and date_to must be in YYYY-MM-DD format"})

        types = _allowed_types(employee)
        data = _allocation_data(employee, types.filtered('requires_allocation'), date_from)
        valid = types.get_work_entry_types_with_valid_allocations(date_from, date_to, employee.id)
        hours_per_day = _hours_per_day(employee, date_from)
        items = []
        for wet in types:
            unit = wet.request_unit
            durations = {'day': ['full'], 'half_day': ['full', 'am', 'pm'],
                         'hour': ['full', 'am', 'pm', 'specific']}.get(unit, ['full'])
            info = data.get(wet)
            items.append({
                **_type_info(wet),
                'requestUnit': unit,                         # day, half_day, hour
                'allowedDurations': durations,               # half days / hours: single-day requests only
                'unit': 'hour' if wet.unit_of_measure == 'hour' else 'day',
                'requiresAllocation': bool(wet.requires_allocation),
                'supportDocument': bool(wet.support_document),
                'isUnpaid': bool(wet.unpaid),
                'validationType': wet.leave_validation_type,
                'available': wet in valid,
                'balance': _balance_tile(wet, info, hours_per_day) if info else None,
            })
        return _response(True, 200, {
            'message': "Leave types fetched successfully",
            'dateFrom': date_from.isoformat(),
            'dateTo': date_to.isoformat(),
            'types': items,
            'count': len(items),
            'durationLabels': {'full': "Full day", 'am': "First half (morning)",
                               'pm': "Second half (afternoon)", 'specific': "Custom hours"},
        })

    # ---------------- preview ------------------------------------------------
    @http.route('/api/mech/leave/preview', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def leave_preview(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        today = _local_today(employee)
        vals, work_entry_type, error = _read_leave_form(employee, _body(), kw, today)
        if error:
            return error
        return _response(True, 200, {
            'message': "Leave duration calculated",
            **_preview_data(employee, vals, work_entry_type, today),
        })

    # ---------------- apply --------------------------------------------------
    @http.route('/api/mech/leave/apply', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def leave_apply(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        today = _local_today(employee)
        body = _body()
        vals, work_entry_type, error = _read_leave_form(employee, body, kw, today)
        if error:
            return error
        files, error = _read_attachments(body)
        if error:
            return error
        if work_entry_type.support_document and not files:
            return _response(False, 400, {
                'message': "%s needs a supporting document (e.g. medical certificate). Please attach it"
                           % work_entry_type.name})

        preview = _preview_data(employee, vals, work_entry_type, today)
        if preview['errors']:
            return _response(False, 400, {'message': preview['errors'][0], 'errors': preview['errors']})

        Leave = request.env['hr.leave'].sudo().with_context(mech_mobile_leave=True)
        Attachment = request.env['ir.attachment'].sudo()
        try:
            with request.env.cr.savepoint():
                attachments = Attachment
                for name, raw in files:
                    attachments |= Attachment.create({
                        'name': name, 'raw': raw, 'res_model': 'hr.leave', 'res_id': 0})
                if attachments:
                    vals['supported_attachment_ids'] = [Command.set(attachments.ids)]
                leave = Leave.create(vals)
                if not leave:
                    raise ValidationError("You do not have enough balance for this leave type")
                stray = attachments.filtered(lambda a: a.res_id != leave.id)
                if stray:
                    stray.write({'res_model': 'hr.leave', 'res_id': leave.id})
                leave.message_post(
                    body="Requested from the mobile app by %s" % employee.name, subtype_xmlid='mail.mt_note')
        except (UserError, ValidationError) as exc:
            return _response(False, 400, {'message': _error_text(exc)})

        _logger.info("Leave request from app: %s (id %s) %s %s..%s -> hr.leave %s",
                     employee.name, employee.id, work_entry_type.name,
                     vals['request_date_from'], vals['request_date_to'], leave.id)
        status = STATUS_BY_STATE.get(leave.state)
        return _response(True, 200, {
            'message': ("Your leave request has been submitted for approval" if status == 'pending'
                        else "Your leave has been recorded"),
            'request': _leave_data(leave, today, detail=True),
            'balance': _balance(employee, today),
        })

    # ---------------- my requests -------------------------------------------
    @http.route('/api/mech/leave/requests', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def leave_requests(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        page, limit, offset, error = _pagination(kw)
        if error:
            return error
        today = _local_today(employee)

        status = str(kw.get('status') or 'all').strip().lower()
        if status not in ('all',) + tuple(STATES_BY_STATUS):
            return _response(False, 400, {'message': "status must be all, pending, approved, rejected or cancelled"})
        raw_year = str(kw.get('year') or '').strip().lower()
        year = None
        if raw_year not in ('', 'all'):
            if not raw_year.isdigit() or not 2000 <= int(raw_year) <= today.year + 1:
                return _response(False, 400, {'message': "year must be a 4 digit year or all"})
            year = int(raw_year)
        elif raw_year == '':
            year = today.year

        base = [('employee_id', '=', employee.id), ('source_leave_id', '=', False)]
        if year:
            base += [('request_date_from', '<=', date(year, 12, 31)), ('request_date_to', '>=', date(year, 1, 1))]
        Leave = request.env['hr.leave'].sudo()

        counts = defaultdict(int)
        for state, count in Leave._read_group(base, ['state'], ['__count']):
            counts[STATUS_BY_STATE.get(state, state)] += count
        domain = list(base)
        if status != 'all':
            domain.append(('state', 'in', STATES_BY_STATUS[status]))
        total = Leave.search_count(domain)
        leaves = Leave.search(domain, offset=offset, limit=limit, order='request_date_from desc, id desc')

        year_total = Leave.search_count([
            ('employee_id', '=', employee.id), ('source_leave_id', '=', False), ('state', '!=', 'cancel'),
            ('request_date_from', '>=', date(today.year, 1, 1)), ('request_date_from', '<=', date(today.year, 12, 31))])
        return _response(True, 200, {
            'requests': [_leave_data(leave, today) for leave in leaves],
            'count': len(leaves),
            'pagination': _page_info(page, limit, total),
            'year': year,
            'status': status,
            'counts': {
                'all': sum(counts.values()),
                'pending': counts['pending'], 'approved': counts['approved'],
                'rejected': counts['rejected'], 'cancelled': counts['cancelled'],
            },
            'thisYearCount': year_total,
            'thisYearLabel': "%d this year" % year_total,
            'filters': [{'key': key, 'label': label} for key, label in
                        (('all', "All"), ('pending', "Pending"), ('approved', "Approved"), ('rejected', "Rejected"))],
        })

    @http.route('/api/mech/leave/requests/<int:leave_id>', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def leave_request_detail(self, leave_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        leave, error = _find_leave(employee, leave_id)
        if error:
            return error
        return _response(True, 200, {
            'message': "Leave request fetched successfully",
            'request': _leave_data(leave, _local_today(employee), detail=True),
        })

    # ---------------- withdraw ----------------------------------------------
    @http.route('/api/mech/leave/requests/<int:leave_id>/withdraw', type='http', auth='public',
                methods=['POST'], csrf=False, cors='*', save_session=False)
    @_json_api
    def leave_withdraw(self, leave_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        leave, error = _find_leave(employee, leave_id)
        if error:
            return error
        if not _can_withdraw(leave):
            return _response(False, 409, {
                'message': "Only pending requests can be withdrawn. Please contact HR to cancel an approved leave"})
        reason = str(_input(_body(), kw, 'reason', 'note') or '').strip()[:REASON_MAX_LENGTH]
        note = "Withdrawn by %s from the mobile app" % employee.name
        if reason:
            note += ": %s" % reason
        try:
            with request.env.cr.savepoint():
                leave.sudo()._force_cancel(note, 'mail.mt_note', notify_responsibles=False)
        except (UserError, ValidationError) as exc:
            return _response(False, 400, {'message': _error_text(exc)})
        today = _local_today(employee)
        _logger.info("Leave %s withdrawn from app by %s (id %s)", leave.id, employee.name, employee.id)
        return _response(True, 200, {
            'message': "Your leave request has been withdrawn",
            'request': _leave_data(leave, today, detail=True),
            'balance': _balance(employee, today),
        })

    # ---------------- supporting document -----------------------------------
    @http.route('/api/mech/leave/requests/<int:leave_id>/attachment/<int:attachment_id>', type='http',
                auth='public', methods=['GET'], csrf=False, cors='*', save_session=False)
    @_json_api
    def leave_attachment(self, leave_id, attachment_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        leave, error = _find_leave(employee, leave_id)
        if error:
            return error
        attachment = _leave_attachments(leave).filtered(lambda a: a.id == attachment_id)
        if not attachment:
            return _response(False, 404, {'message': "Document not found on this leave request"})
        stream = request.env['ir.binary']._get_stream_from(attachment)
        return stream.get_response(as_attachment=_to_bool(kw.get('download')))

    # ---------------- statement (download / e-mail icons) --------------------
    @http.route('/api/mech/leave/statement/download', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def leave_statement_download(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        today = _local_today(employee)
        year, error = _statement_year(kw, today)
        if error:
            return error
        pdf, _report = _render_pdf([STATEMENT_REPORT], employee.ids,
                                   data={'statement': _leave_statement(employee, year, today)})
        if not pdf:
            return _response(False, 503, {'message': "The leave statement is not available. Please contact HR"})
        return _pdf_response(pdf, 'Leave-Statement-%d-%s' % (year, employee.name),
                             download=_to_bool(kw.get('download')))

    @http.route('/api/mech/leave/statement/email', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def leave_statement_email(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        today = _local_today(employee)
        body = _body()
        year, error = _statement_year(dict(kw, year=_input(body, kw, 'year') or ''), today)
        if error:
            return error
        email, error = _employee_email(employee, _input(body, kw, 'send_to', 'sendTo'))
        if error:
            return error
        error = _email_rate_limited(employee)
        if error:
            return error
        pdf, _report = _render_pdf([STATEMENT_REPORT], employee.ids,
                                   data={'statement': _leave_statement(employee, year, today)})
        if not pdf:
            return _response(False, 503, {'message': "The leave statement is not available. Please contact HR"})
        _send_document_email(
            employee, email, "Leave statement %d - %s" % (year, employee.name),
            "Please find attached your leave statement for %d." % year,
            [('Leave-Statement-%d-%s.pdf' % (year, employee.name), pdf)], 'hr.employee', employee.id)
        return _response(True, 200, {
            'message': "Your leave statement has been sent to %s" % _mask_email(email),
            'sentTo': _mask_email(email),
            'year': year,
        })

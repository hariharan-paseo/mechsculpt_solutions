# -*- coding: utf-8 -*-
"""
MechSculpt ESS - Home / check-in screen, Notices badge and Admin > Team attendance
(new in 20.0.1.8.0, MechSculpt hand-off of 7 Dec 2026)

GET /api/mech/home                     Bearer: attendance state + shift + late minutes, badges, employee
GET /api/mech/notices/unread-count     Bearer: {"count": 3}  (the app shows 99+ above 99 and hides 0)
GET /api/mech/admin/attendance         Bearer (app admins only): ?date=2026-11-11&q=&status=&page=&limit=
                                       date defaults to today in the company time zone

Late minutes are computed on the server from the employee's working schedule (the same schedule,
grace time and leave rules as the attendance calendar), never on the phone:
  - before check-in: minutes since the shift start, once past the grace time ("Late 12m" chip)
  - after check-in : first check-in minus the shift start (0 when within the grace time)
"""
import logging
from datetime import datetime

import pytz

from odoo import fields, http
from odoo.http import request

from .api_mech import _response, _json_api, _pagination, _page_info, _search_term
from .api_employee import _current_employee, _iso, login_employee_data
from .api_attendance_calendar import _EmployeeCalendar, STATUSES, _legend
from .api_ess_common import _employee_code, _time12

_logger = logging.getLogger(__name__)

ATTENDANCE_STATES = {
    'not_checked_in': "Not checked in",
    'checked_in': "Checked in",
    'on_break': "On break",
    'on_permission': "On permission",
    'checked_out': "Checked out",
}
WORK_MODES = {'office': "Office", 'home': "Home", 'customer_site': "Customer site"}
ADMIN_GROUPS = ('hr_attendance.group_hr_attendance_officer', 'hr_attendance.group_hr_attendance_manager',
                'hr.group_hr_manager')
ADMIN_MAX_EMPLOYEES = 500


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _hhmm12(text):
    if not text:
        return None
    hour, minute = (int(x) for x in text.split(':'))
    return _time12(datetime(2000, 1, 1, hour % 24, minute))


def notices_unread_count(employee):
    '''Published notices (announcements) of the employee's company that the employee has not opened.'''
    if 'hr.announcement.read' not in request.env:
        return 0
    from .announcement_api import _visible           # same rule as the Notices list
    announcements, by_ann = _visible(employee)
    return sum(1 for ann in announcements if not by_ann[ann.id].read_date)


def notifications_unread_count(employee):
    return request.env['mech.mobile.notification'].sudo().search_count(
        [('employee_id', '=', employee.id), ('is_read', '=', False)])


def _badge(count):
    return {'count': count, 'display': ('99+' if count > 99 else str(count)) if count else None,
            'visible': count > 0}


def _active_time_request(employee, now_utc):
    '''Permission / break request (pending or approved) covering this moment.'''
    return request.env['mech.mobile.request'].sudo().search([
        ('employee_id', '=', employee.id),
        ('request_type', 'in', ('permission', 'break')),
        ('state', 'in', ('pending', 'done')),
        ('start_datetime', '<=', now_utc),
        ('end_datetime', '>', now_utc),
    ], order='start_datetime desc', limit=1)


def _late_before_check_in(cal, day, day_data):
    '''Minutes since the shift start (after leave rules) when the employee has not checked in yet.'''
    if day_data['hasAttendance'] or not day_data['isWorkingDay'] or day != cal.today:
        return 0
    schedule, periods = cal.schedule_on(day)
    leaves = cal.leaves.get(day, [])
    _expected, check_periods = cal._expected(schedule, periods, leaves, False)
    if not check_periods:
        return 0
    shift_start = cal._at(day, check_periods[0][0])
    late = int((cal.now_utc - shift_start).total_seconds() // 60)
    return late if late > cal.grace else 0


def attendance_home(employee):
    '''The "attendance" block of GET /api/mech/home.'''
    today = _today(employee)
    cal = _EmployeeCalendar(employee, today, today)
    day = cal.today
    data = cal.day_data(day)
    now_utc = cal.now_utc
    Attendance = request.env['hr.attendance'].sudo()

    open_att = Attendance.search([('employee_id', '=', employee.id), ('check_out', '=', False)],
                                 order='check_in desc', limit=1)
    last_today = Attendance.search([('employee_id', '=', employee.id), ('date', '=', day)],
                                   order='check_in desc', limit=1)
    first_today = Attendance.search([('employee_id', '=', employee.id), ('date', '=', day)],
                                    order='check_in asc', limit=1)
    active_request = _active_time_request(employee, now_utc)

    if open_att:
        state = 'checked_in'
        if active_request:
            state = 'on_break' if active_request.request_type == 'break' else 'on_permission'
    elif last_today:
        state = 'checked_out'
    else:
        state = 'not_checked_in'

    if data['hasAttendance']:
        late = data['lateMinutes']
    else:
        late = _late_before_check_in(cal, day, data)

    schedule = data['schedule']
    current = open_att or last_today
    work_mode = current.check_in_type if current and 'check_in_type' in current._fields else None
    local = cal._local
    tz_name = cal.tz.zone
    return {
        'state': state,
        'stateLabel': ATTENDANCE_STATES[state],
        'date': day.isoformat(),
        'timezone': tz_name,
        'isWorkingDay': data['isWorkingDay'],
        'isWeekend': data['isWeekend'],
        'isPublicHoliday': data['isPublicHoliday'],
        'publicHolidayName': data['publicHolidayName'],
        'onLeave': data['onLeave'],
        'shift_start': schedule.get('start'),
        'shift_end': schedule.get('end'),
        'shiftStartDisplay': _hhmm12(schedule.get('start')),
        'shiftEndDisplay': _hhmm12(schedule.get('end')),
        'shiftName': schedule.get('shiftName'),
        'isFlexible': schedule.get('isFlexible'),
        'checked_in_at': _iso(open_att.check_in if open_att else (first_today.check_in if first_today else None)),
        'checkedInTime': local(open_att.check_in or first_today.check_in).strftime('%H:%M')
        if (open_att or first_today) else None,
        'checked_out_at': _iso(last_today.check_out) if (not open_att and last_today) else None,
        'checkedOutTime': local(last_today.check_out).strftime('%H:%M')
        if (not open_att and last_today and last_today.check_out) else None,
        'attendanceId': current.id if current else None,
        'late_minutes': late,
        'isLate': late > 0,
        'lateLabel': ("Late %dm" % late) if late > 0 else "On time",     # chip: amber / green
        'graceMinutes': cal.grace,
        'work_mode': work_mode or None,
        'workModeLabel': WORK_MODES.get(work_mode) if work_mode else None,
        'job': {'id': current.job_id.id, 'name': current.job_id.name}
        if current and 'job_id' in current._fields and current.job_id else None,
        'workedHours': data['workedHours'],
        'workedHoursDisplay': data['workedHoursDisplay'],
        'missingCheckOut': bool(open_att and open_att.check_in and local(open_att.check_in).date() < day),
        # buttons: after check-out "View attendance" is hidden and "Check in again" is shown
        'showViewAttendance': state != 'checked_out',
        'showCheckInAgain': state == 'checked_out',
        'activeRequest': {
            'requestId': active_request.id,
            'requestType': active_request.request_type,
            'status': active_request.state,
            'endTime': local(active_request.end_datetime).strftime('%H:%M'),
        } if (active_request and state in ('on_break', 'on_permission')) else None,
        'dayStatus': data['status'],
        'dayStatusLabel': data['statusLabel'],
    }


def _today(employee):
    tz = pytz.timezone(employee._get_tz() or 'UTC')
    return pytz.utc.localize(fields.Datetime.now()).astimezone(tz).date()


def _is_app_admin(employee):
    emp = employee.sudo()
    if emp.mobile_is_admin:
        return True
    user = emp.user_id
    if not user:
        return False
    for xmlid in ADMIN_GROUPS:
        if request.env.ref(xmlid, raise_if_not_found=False) and user.has_group(xmlid):
            return True
    return False


# ---------------------------------------------------------------------------
# controller
# ---------------------------------------------------------------------------
class MechHomeController(http.Controller):

    @http.route('/api/mech/home', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def home(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        notices = notices_unread_count(employee)
        notifications = notifications_unread_count(employee)
        approvals = sum(request.env['mech.approval']._pending_counts(employee).values())
        return _response(True, 200, {
            'message': "Home fetched successfully",
            'employee': login_employee_data(employee),
            'attendance': attendance_home(employee),
            'badges': {
                'notices_unread': notices,
                'notices': _badge(notices),
                'notifications_unread': notifications,
                'notifications': _badge(notifications),
                'approvals': _badge(approvals),
            },
            'isAdmin': _is_app_admin(employee),
            'serverTime': _iso(fields.Datetime.now()),
        })

    @http.route('/api/mech/notices/unread-count', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def notices_unread(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        count = notices_unread_count(employee)
        return _response(True, 200, {
            'message': "Unread notices fetched successfully",
            'count': count,
            **{k: v for k, v in _badge(count).items() if k != 'count'},
        })

    # ------------------------------------------------------------------
    # Admin > Team attendance
    # ------------------------------------------------------------------
    @http.route('/api/mech/admin/attendance', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def admin_attendance(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        if not _is_app_admin(employee):
            return _response(False, 403, {'message': "Only admins can see this page."})
        page, limit, offset, error = _pagination(kw)
        if error:
            return error

        company = employee.company_id.sudo()
        tz_name = company.partner_id.tz or employee._get_tz() or 'UTC'
        today = pytz.utc.localize(fields.Datetime.now()).astimezone(pytz.timezone(tz_name)).date()
        day = today
        date_str = str(kw.get('date') or '').strip()
        if date_str:
            try:
                day = datetime.strptime(date_str, '%Y-%m-%d').date()
            except ValueError:
                return _response(False, 400, {'message': "date must be in YYYY-MM-DD format"})
        status = str(kw.get('status') or '').strip()
        if status and status not in STATUSES:
            return _response(False, 400, {'message': "status must be one of: %s" % ', '.join(STATUSES)})

        domain = [('company_id', '=', company.id)]
        term = _search_term(kw)
        if term:
            domain += ['|', '|', ('name', 'ilike', term), ('barcode', 'ilike', term),
                       ('department_id.name', 'ilike', term)]
        Employee = request.env['hr.employee'].sudo()
        employees = Employee.search(domain, order='name', limit=ADMIN_MAX_EMPLOYEES)

        rows = []
        for emp in employees:
            try:
                day_data = _EmployeeCalendar(emp, day, day).day_data(day)
            except Exception:
                _logger.warning("Team attendance: employee %s could not be read", emp.id, exc_info=True)
                continue
            rows.append({
                'employee': {
                    'id': emp.id,
                    'name': emp.name,
                    'code': _employee_code(emp),
                    'jobTitle': emp.job_title or emp.job_id.name or None,
                    'department': emp.department_id.name or None,
                    'hasPhoto': bool(emp.image_1920),
                },
                'status': day_data['status'],
                'statusLabel': day_data['statusLabel'],
                'color': day_data['color'],
                'backgroundColor': day_data['backgroundColor'],
                'firstCheckIn': day_data['firstCheckIn'],
                'lastCheckOut': day_data['lastCheckOut'],
                'isCheckedIn': day_data['isCheckedIn'],
                'isLate': day_data['isLate'],
                'lateMinutes': day_data['lateMinutes'],
                'workedHours': day_data['workedHours'],
                'workedHoursDisplay': day_data['workedHoursDisplay'],
                'shiftStart': day_data['schedule'].get('start'),
                'shiftEnd': day_data['schedule'].get('end'),
                'checkInType': day_data['sessions'][0]['checkInType'] if day_data['sessions'] else None,
            })

        summary = {key: 0 for key in STATUSES}
        for row in rows:
            summary[row['status']] += 1
        late_count = sum(1 for row in rows if row['isLate'])
        if status:
            rows = [row for row in rows if row['status'] == status]
        total = len(rows)
        return _response(True, 200, {
            'message': "Team attendance fetched successfully",
            'date': day.isoformat(),
            'today': today.isoformat(),
            'isToday': day == today,
            'timezone': tz_name,
            'company': {'id': company.id, 'name': company.name},
            'summary': {
                'employees': len(employees),
                # came in today (on time, late, short hours, still checked in, worked on an off day)
                'present': sum(summary[k] for k in ('present', 'late', 'short_hours', 'checked_in',
                                                    'worked_on_off_day')),
                'late': late_count,
                'absent': summary['absent'],
                'notCheckedIn': summary['not_checked_in'],
                'onLeave': summary['leave'] + summary['half_day_leave'],
                'statusCounts': summary,
            },
            'employees': rows[offset:offset + limit],
            'count': len(rows[offset:offset + limit]),
            'pagination': _page_info(page, limit, total),
            'legend': _legend(),
        })

# -*- coding: utf-8 -*-
"""
MechSculpt ESS - attendance calendar (logged-in employee), based on the working schedule

GET /api/mech/employee/attendance/today      Bearer, ?date=2026-12-02 (optional, default today)
GET /api/mech/employee/attendance/monthly    Bearer, ?month=2026-11  (or ?year=2026&month=11, default this month)

Every day is compared with the employee's working schedule *on that date*
(the schedule of the contract version in effect, normally the one generated from the
company shift lines of paseo_ms_hrms: Company > Work Schedule > Apply):

    working day / week off     the schedule has working hours that day or not
    shift start / end / break  from the schedule's periods of the day
    expected hours             schedule hours, minus public holiday / leave
    late / early leave         first check-in after shift start, last check-out before shift end
                               (allowing the grace minutes set in Settings > General Settings > Mobile App)
    short / extra hours        hours worked vs expected hours
    overtime                   hr.overtime.request of the day (paseo_ms_hrms)

Each day gets one "status" with its own colours; the "legend" lists them all.
All times are in the employee's time zone.
"""
import calendar as pycalendar
import logging
from collections import defaultdict
from datetime import date, datetime, time, timedelta

import pytz

from odoo import fields, http
from odoo.http import request

from .api_mech import _response, _json_api
from .api_employee import _current_employee, _iso

_logger = logging.getLogger(__name__)

# status -> label, colour (dot / text), background (cell).  Order = order of the legend.
STATUSES = {
    'present':           ("Present",            '#2E7D32', '#E8F5E9'),
    'late':              ("Late",               '#D81B60', '#FCE4EC'),
    'short_hours':       ("Short Hours",        '#6D4C41', '#EFEBE9'),
    'checked_in':        ("Checked In",         '#00897B', '#E0F2F1'),
    'worked_on_off_day': ("Worked on Off Day",  '#283593', '#E8EAF6'),
    'half_day_leave':    ("Half-day Leave",     '#F9A825', '#FFF8E1'),
    'leave':             ("On Leave",           '#EF6C00', '#FFF3E0'),
    'public_holiday':    ("Public Holiday",     '#6A1B9A', '#F3E5F5'),
    'weekend':           ("Week Off",           '#757575', '#F5F5F5'),
    'absent':            ("Absent",             '#C62828', '#FFEBEE'),
    'not_checked_in':    ("Not Checked In",     '#1565C0', '#E3F2FD'),
    'no_schedule':       ("No Fixed Schedule",  '#78909C', '#ECEFF1'),
    'upcoming':          ("Upcoming",           '#9E9E9E', '#FFFFFF'),
    'not_joined':        ("Before Joining",     '#BDBDBD', '#FAFAFA'),
}
MAX_MONTHS_BACK = 36       # how far back the monthly API may go
WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def _legend():
    return [{'status': key, 'label': label, 'color': color, 'backgroundColor': bg}
            for key, (label, color, bg) in STATUSES.items()]


def _hours_display(hours):
    minutes = int(round((hours or 0.0) * 60))
    sign = '-' if minutes < 0 else ''
    minutes = abs(minutes)
    return '%s%d:%02d' % (sign, minutes // 60, minutes % 60)


def _float_time(hour):
    '''8.5 -> "08:30"'''
    if hour is None:
        return None
    minutes = int(round(hour * 60))
    return '%02d:%02d' % (minutes // 60, minutes % 60)


def _days(start, end):
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)


def _overlap_hours(a_from, a_to, b_from, b_to):
    return max((min(a_to, b_to) - max(a_from, b_from)).total_seconds() / 3600.0, 0.0)


# ---------------------------------------------------------------------------
# the employee's month
# ---------------------------------------------------------------------------
class _EmployeeCalendar:
    '''Everything needed to describe the days of one employee between two dates.'''

    def __init__(self, employee, date_from, date_to):
        self.employee = employee
        self.env = employee.env
        self.company = employee.company_id.sudo()
        self.tz = pytz.timezone(employee._get_tz() or 'UTC')
        self.now_utc = fields.Datetime.now()
        self.today = pytz.utc.localize(self.now_utc).astimezone(self.tz).date()
        self.date_from, self.date_to = date_from, date_to
        self.joining_date = employee.sudo().first_contract_date
        self.grace = self.company.mobile_attendance_grace_minutes or 0     # minutes

        # UTC bounds of the local period
        self.start_utc = self._to_utc(datetime.combine(date_from, time.min))
        self.end_utc = self._to_utc(datetime.combine(date_to + timedelta(days=1), time.min))

        self._calendar_per_day = {}
        self._attendances_per_calendar = {}
        self.attendances = self._load_attendances()
        self.holidays = self._load_public_holidays()
        self.leaves = self._load_leaves()
        self.overtime = self._load_overtime()

    # ---- time helpers ----------------------------------------------------------
    def _to_utc(self, local_naive):
        return self.tz.localize(local_naive).astimezone(pytz.utc).replace(tzinfo=None)

    def _local(self, utc_naive):
        return pytz.utc.localize(utc_naive).astimezone(self.tz) if utc_naive else None

    def _at(self, day, hour):
        '''Local date + float hour (8.5) -> naive UTC datetime.'''
        return self._to_utc(datetime.combine(day, time.min) + timedelta(hours=hour))

    def _local_dates(self, utc_from, utc_to):
        '''Local days covered by a UTC period (the end moment itself is excluded).'''
        first = self._local(utc_from).date()
        last = self._local(max(utc_to - timedelta(seconds=1), utc_from)).date()
        return _days(max(first, self.date_from), min(last, self.date_to))

    # ---- working schedule --------------------------------------------------------
    def calendar_on(self, day):
        '''Working schedule of the contract version in effect on ``day``.'''
        if day not in self._calendar_per_day:
            calendar = self.employee._get_calendars(day).get(self.employee.id) \
                or self.employee.resource_calendar_id
            self._calendar_per_day[day] = calendar.sudo()
        return self._calendar_per_day[day]

    def _periods(self, calendar, day):
        '''Work periods of the schedule on ``day``, sorted: [(hour_from, hour_to, attendance)].'''
        if calendar.id not in self._attendances_per_calendar:
            self._attendances_per_calendar[calendar.id] = calendar._get_attendances_by_date(
                self.date_from, self.date_to)
        attendances = self._attendances_per_calendar[calendar.id][day].filtered(lambda a: a._is_work_period())
        periods = []
        for att in attendances:
            if att.duration_based:            # "8 hours" without fixed times
                periods.append((None, None, att))
            else:
                periods.append((att.hour_from, att.hour_to, att))
        return sorted(periods, key=lambda p: (p[0] is None, p[0] or 0.0))

    @staticmethod
    def _period_hours(period):
        h_from, h_to, att = period
        return att.duration_hours if h_from is None else max(h_to - h_from, 0.0)

    def _shift_name(self, calendar, day):
        '''Name of the company shift line (paseo_ms_hrms) that generated this day, if any.'''
        if calendar != self.company.hrms_calendar_id:
            return None
        weekday = day.weekday()
        shift = self.company.hrms_shift_ids.filtered(
            lambda s: int(s.day_from) <= weekday <= int(s.day_to))[:1]
        return shift.name or None

    def schedule_on(self, day):
        '''(schedule dict for the API, list of timed periods).'''
        calendar = self.calendar_on(day)
        base = {
            'calendarId': calendar.id or None,
            'calendarName': calendar.name or None,
        }
        if not calendar or calendar._is_flexible():
            return dict(base, isFlexible=True, isWorkingDay=True, shiftName=None,
                        start=None, end=None, breaks=[],
                        scheduledHours=calendar.hours_per_day or None if calendar else None), []

        periods = self._periods(calendar, day)
        timed = [p for p in periods if p[0] is not None]
        breaks = [{'from': _float_time(a[1]), 'to': _float_time(b[0]),
                   'hours': round(b[0] - a[1], 2)}
                  for a, b in zip(timed, timed[1:]) if b[0] > a[1]]
        return dict(
            base,
            isFlexible=False,
            isWorkingDay=bool(periods),
            shiftName=self._shift_name(calendar, day) if periods else None,
            start=_float_time(timed[0][0]) if timed else None,
            end=_float_time(timed[-1][1]) if timed else None,
            breaks=breaks,
            scheduledHours=round(sum(self._period_hours(p) for p in periods), 2),
        ), timed

    # ---- data ------------------------------------------------------------------
    def _load_attendances(self):
        records = self.env['hr.attendance'].sudo().search([
            ('employee_id', '=', self.employee.id),
            ('date', '>=', self.date_from),
            ('date', '<=', self.date_to),
        ], order='check_in')
        by_day = defaultdict(list)
        for att in records:
            by_day[att.date].append(att)
        return by_day

    def _load_public_holidays(self):
        calendars = self.employee.version_ids.resource_calendar_id | self.employee.resource_calendar_id
        Leaves = self.env['resource.calendar.leaves'].sudo()
        holidays = Leaves.search([
            ('resource_id', '=', False),                 # not one employee's time off
            ('count_as', '=', 'absence'),                # a training day is not a holiday
            ('date_from', '<', self.end_utc),
            ('date_to', '>', self.start_utc),
            ('company_id', 'in', [self.company.id, False]),
            ('calendar_id', 'in', calendars.ids + [False]),
        ], order='date_from')
        by_day = defaultdict(list)
        for holiday in holidays:
            for day in self._local_dates(holiday.date_from, holiday.date_to):
                # a holiday of one schedule only counts on the days that schedule applies
                if holiday.calendar_id and holiday.calendar_id != self.calendar_on(day):
                    continue
                by_day[day].append(holiday.name or "Public Holiday")
        return by_day

    def _load_leaves(self):
        leaves = self.env['hr.leave'].sudo().search([
            ('employee_id', '=', self.employee.id),
            ('state', '=', 'validate'),                  # approved only
            ('request_date_from', '<=', self.date_to),
            ('request_date_to', '>=', self.date_from),
        ], order='request_date_from')
        by_day = defaultdict(list)
        for leave in leaves:
            first, last = leave.request_date_from, leave.request_date_to or leave.request_date_from
            single_day = first == last
            for day in _days(max(first, self.date_from), min(last, self.date_to)):
                # half day / hours: only a one-day request can be partial
                duration = leave.request_duration if single_day else 'full'
                by_day[day].append({
                    'id': leave.id,
                    'type': leave.work_entry_type_id.name,
                    'duration': duration,                 # full, am, pm, specific (hours)
                    'durationLabel': {'full': "Full Day", 'am': "Morning", 'pm': "Afternoon",
                                      'specific': "Hours"}.get(duration, duration),
                    'hours': round(leave.number_of_hours, 2) if single_day else None,
                    'isPartial': duration != 'full',
                })
        return by_day

    def _load_overtime(self):
        '''Overtime entries (paseo_ms_hrms) of the period, refused ones left out.'''
        records = self.env['hr.overtime.request'].sudo().search([
            ('employee_id', '=', self.employee.id),
            ('date', '>=', self.date_from),
            ('date', '<=', self.date_to),
            ('state', '!=', 'refused'),
        ], order='start_datetime')
        by_day = defaultdict(list)
        for ot in records:
            start, end = self._local(ot.start_datetime), self._local(ot.end_datetime)
            by_day[ot.date].append({
                'id': ot.id,
                'reference': ot.name,
                'start': _iso(ot.start_datetime),
                'end': _iso(ot.end_datetime),
                'startTime': start.strftime('%H:%M') if start else None,
                'endTime': end.strftime('%H:%M') if end else None,
                'hours': round(ot.hours, 2),
                'approvedHours': round(ot._hrms_paid_hours(), 2) if ot.state == 'approved' else 0.0,
                'state': ot.state,                       # draft, submitted, approved
                'dayType': ot.day_type,                  # normal, sunday, public_holiday
                'isRunning': ot.is_running,
                'reason': ot.reason or None,
                'jobNumber': ot.job_number.display_name or None,
            })
        return by_day

    # ---- one day ---------------------------------------------------------------
    def _session(self, att, day, breaks_utc):
        check_in, check_out = self._local(att.check_in), self._local(att.check_out)
        missing_check_out = not att.check_out and day < self.today   # forgot to check out
        if att.check_out:
            end, hours = att.check_out, att.worked_hours
        elif missing_check_out:
            end, hours = None, 0.0
        else:                               # still checked in today: count until now
            end = self.now_utc
            hours = max((end - att.check_in).total_seconds() / 3600.0, 0.0)
        # "workedHours" is what Odoo shows: check out - check in - break entered on the attendance.
        # The scheduled break is NOT deducted from it; it is only reported, and used to compare
        # the day with the expected (schedule) hours, which don't include the break.
        break_hours = 0.0
        if end and not att.break_duration:
            break_hours = sum(_overlap_hours(att.check_in, end, b_from, b_to) for b_from, b_to in breaks_utc)
        return {
            'attendanceId': att.id,
            'checkIn': _iso(att.check_in),
            'checkOut': _iso(att.check_out),
            'checkInTime': check_in.strftime('%H:%M') if check_in else None,
            'checkOutTime': check_out.strftime('%H:%M') if check_out else None,
            'workedHours': round(hours, 2),
            'workedHoursDisplay': _hours_display(hours),
            '_hours': hours,                              # unrounded, removed by day_data()
            'scheduledBreakHours': round(break_hours, 2),
            'isOpen': not att.check_out and not missing_check_out,
            'missingCheckOut': missing_check_out,
            'checkInType': att.check_in_type or None,
            'job_id': att.job_id.id or None,
            'job_name': att.job_id.name or None,
        }

    def _expected(self, schedule, periods, leaves, off_day):
        '''
        Expected hours and the timed periods to check late / early leave against,
        after public holiday, week off and leave.
        '''
        if schedule['isFlexible']:
            return None, []
        if off_day:
            return 0.0, []
        expected = schedule['scheduledHours'] or 0.0
        partial = [l for l in leaves if l['isPartial']]
        if not partial:
            return expected, periods
        leave = partial[0]
        if leave['duration'] in ('am', 'pm'):
            skip = 'morning' if leave['duration'] == 'am' else 'afternoon'
            left = [p for p in periods if p[2].day_period != skip]
            if left and len(left) < len(periods):       # schedule has a morning and afternoon part
                return round(sum(self._period_hours(p) for p in left), 2), left
            return round(expected / 2.0, 2), []          # one long period: half, no time check
        # leave in hours
        hours = sum(l['hours'] or 0.0 for l in partial)
        return round(max(expected - hours, 0.0), 2), []

    def day_data(self, day):
        attendances = self.attendances.get(day, [])
        holidays = self.holidays.get(day, [])
        leaves = self.leaves.get(day, [])
        overtime = self.overtime.get(day, [])
        schedule, periods = self.schedule_on(day)
        flexible = schedule['isFlexible']
        week_off = not schedule['isWorkingDay']
        full_leave = any(not leave['isPartial'] for leave in leaves)
        off_day = bool(holidays) or week_off or full_leave

        expected, check_periods = self._expected(schedule, periods, leaves, off_day)
        breaks_utc = [(self._at(day, a[1]), self._at(day, b[0]))
                      for a, b in zip(periods, periods[1:]) if b[0] > a[1]]
        sessions = [self._session(att, day, breaks_utc) for att in attendances]
        is_open = any(s['isOpen'] for s in sessions)
        missing_out = any(s['missingCheckOut'] for s in sessions)
        closed_day = sessions and not is_open and not missing_out
        # add up first, round once: adding rounded sessions can be a minute off Odoo's total
        worked = sum(s.pop('_hours') for s in sessions)
        # hours to compare with the schedule (scheduled break taken out)
        net_worked = max(worked - sum(s['scheduledBreakHours'] for s in sessions), 0.0)

        # ---- compare with the schedule
        late = early = 0
        if sessions and check_periods:
            shift_start = self._at(day, check_periods[0][0])
            late = int((attendances[0].check_in - shift_start).total_seconds() // 60)
            if closed_day:
                shift_end = self._at(day, check_periods[-1][1])
                early = int((shift_end - max(a.check_out for a in attendances)).total_seconds() // 60)
        is_late = late > self.grace
        is_early = early > self.grace
        short = (expected - net_worked) if (closed_day and expected) else 0.0
        is_short = short * 60 > self.grace
        extra = max(net_worked - (expected or 0.0), 0.0) if (closed_day and expected is not None) else 0.0

        # ---- status, most important first
        if leaves and not full_leave and not holidays:
            status = 'half_day_leave'
        elif sessions:
            if is_open:
                status = 'checked_in'
            elif off_day:
                status = 'worked_on_off_day'
            elif is_late:
                status = 'late'
            elif is_short:
                status = 'short_hours'
            else:
                status = 'present'
        elif holidays:
            status = 'public_holiday'
        elif week_off:
            status = 'weekend'
        elif leaves:
            status = 'leave'
        elif self.joining_date and day < self.joining_date:
            status = 'not_joined'
        elif day > self.today:
            status = 'upcoming'
        elif flexible:
            status = 'no_schedule'
        elif day == self.today:
            status = 'not_checked_in'
        else:
            status = 'absent'

        label, color, background = STATUSES[status]
        last_out = max((a.check_out for a in attendances if a.check_out), default=None)
        ot_hours = sum(o['hours'] for o in overtime)
        ot_approved = sum(o['approvedHours'] for o in overtime)
        return {
            'date': day.isoformat(),
            'day': day.day,
            'weekday': day.strftime('%A'),
            'status': status,
            'statusLabel': label,
            'color': color,
            'backgroundColor': background,
            'isToday': day == self.today,
            'isFuture': day > self.today,
            'schedule': dict(schedule, expectedHours=expected,
                             expectedHoursDisplay=_hours_display(expected) if expected is not None else None),
            'isWorkingDay': not off_day,
            'isWeekend': week_off,
            'isPublicHoliday': bool(holidays),
            'publicHolidayName': ', '.join(holidays) or None,
            'onLeave': bool(leaves),
            'leaves': leaves,
            'hasAttendance': bool(sessions),
            'isCheckedIn': is_open,
            'missingCheckOut': missing_out,
            'firstCheckIn': sessions[0]['checkInTime'] if sessions else None,
            'lastCheckOut': self._local(last_out).strftime('%H:%M') if (last_out and closed_day) else None,
            'workedHours': round(worked, 2),
            'workedHoursDisplay': _hours_display(worked),
            'isLate': is_late,
            'lateMinutes': late if is_late else 0,
            'isEarlyLeave': is_early,
            'earlyLeaveMinutes': early if is_early else 0,
            'isShortHours': is_short,
            'shortHours': round(short, 2) if is_short else 0.0,
            'shortHoursDisplay': _hours_display(short) if is_short else None,
            'extraHours': round(extra, 2),
            'extraHoursDisplay': _hours_display(extra),
            'overtime': {
                'hours': round(ot_hours, 2),
                'approvedHours': round(ot_approved, 2),
                'entries': overtime,
            },
            'sessions': sessions,
        }

    # ---- schedules used in the period, for the app header ------------------------
    def schedules_used(self):
        result = []
        for calendar in {c for c in self._calendar_per_day.values()}:
            if not calendar:
                continue
            shifts = []
            if calendar == self.company.hrms_calendar_id:
                for s in self.company.hrms_shift_ids:
                    days = WEEKDAYS[int(s.day_from)] if s.day_from == s.day_to \
                        else '%s-%s' % (WEEKDAYS[int(s.day_from)], WEEKDAYS[int(s.day_to)])
                    shifts.append({
                        'name': s.name, 'days': days,
                        'start': _float_time(s.hour_from), 'end': _float_time(s.hour_to),
                        'breakFrom': _float_time(s.break_from) if s.break_from and s.break_to else None,
                        'breakTo': _float_time(s.break_to) if s.break_from and s.break_to else None,
                        'hoursPerDay': round(s.hours_per_day, 2),
                    })
            days = [d for d, c in self._calendar_per_day.items() if c == calendar]
            result.append({
                'calendarId': calendar.id,
                'calendarName': calendar.name,
                'isFlexible': calendar._is_flexible(),
                'isCompanySchedule': calendar == self.company.hrms_calendar_id,
                'hoursPerWeek': round(calendar.hours_per_week, 2),
                'hoursPerDay': round(calendar.hours_per_day, 2),
                'fromDate': min(days).isoformat(),
                'toDate': max(days).isoformat(),
                'shifts': shifts,
            })
        return sorted(result, key=lambda r: r['fromDate'])


def _employee_info(employee, tz_name):
    return {
        'id': employee.id,
        'name': employee.name,
        'company': {'id': employee.company_id.id, 'name': employee.company_id.name},
        'timezone': tz_name,
    }


def _parse_month(kw, today):
    '''?month=2026-11 or ?year=2026&month=11 -> date(2026, 11, 1). Returns (first_day, error_response).'''
    month = str(kw.get('month') or '').strip()
    year = str(kw.get('year') or '').strip()
    try:
        if month and '-' in month:
            first = datetime.strptime(month, '%Y-%m').date()
        elif month or year:
            first = date(int(year or today.year), int(month or today.month), 1)
        else:
            first = today.replace(day=1)
    except ValueError:
        return None, _response(False, 400, {'message': "month must be YYYY-MM (or send year and month numbers)"})

    oldest = (today.replace(day=1) - timedelta(days=31 * MAX_MONTHS_BACK)).replace(day=1)
    if first < oldest:
        return None, _response(False, 400, {'message': "You can see up to %d months back" % MAX_MONTHS_BACK})
    if first > today.replace(day=1) + timedelta(days=366):
        return None, _response(False, 400, {'message': "You can see up to 12 months ahead"})
    return first, None


def _summary(days):
    counts = {key: 0 for key in STATUSES}
    for d in days:
        counts[d['status']] += 1
    worked = sum(d['workedHours'] for d in days)
    expected = sum(d['schedule']['expectedHours'] or 0.0 for d in days)
    expected_to_date = sum(d['schedule']['expectedHours'] or 0.0 for d in days if not d['isFuture'])
    short = sum(d['shortHours'] for d in days)
    extra = sum(d['extraHours'] for d in days)
    return {
        'presentDays': sum(1 for d in days if d['hasAttendance']),
        'absentDays': counts['absent'],
        # approved leave on scheduled working days (half day = 0.5), even if the employee came in
        'leaveDays': sum(0.5 if all(l['isPartial'] for l in d['leaves']) else 1
                         for d in days if d['onLeave'] and not d['isWeekend'] and not d['isPublicHoliday']),
        'halfDayLeaves': counts['half_day_leave'],
        'publicHolidays': sum(1 for d in days if d['isPublicHoliday']),
        'weekOffs': sum(1 for d in days if d['isWeekend'] and not d['isPublicHoliday']),
        'scheduledWorkingDays': sum(1 for d in days if not d['isWeekend'] and not d['isPublicHoliday']),
        'workedOnOffDays': counts['worked_on_off_day'],
        'lateDays': sum(1 for d in days if d['isLate']),
        'lateMinutes': sum(d['lateMinutes'] for d in days),
        'earlyLeaveDays': sum(1 for d in days if d['isEarlyLeave']),
        'earlyLeaveMinutes': sum(d['earlyLeaveMinutes'] for d in days),
        'shortHoursDays': sum(1 for d in days if d['isShortHours']),
        'missingCheckOutDays': sum(1 for d in days if d['missingCheckOut']),
        'expectedHours': round(expected, 2),
        'expectedHoursDisplay': _hours_display(expected),
        'expectedHoursToDate': round(expected_to_date, 2),
        'workedHours': round(worked, 2),
        'workedHoursDisplay': _hours_display(worked),
        'shortHours': round(short, 2),
        'shortHoursDisplay': _hours_display(short),
        'extraHours': round(extra, 2),
        'extraHoursDisplay': _hours_display(extra),
        'overtimeHours': round(sum(d['overtime']['hours'] for d in days), 2),
        'overtimeApprovedHours': round(sum(d['overtime']['approvedHours'] for d in days), 2),
        'statusCounts': counts,
    }


# ---------------------------------------------------------------------------
# controller
# ---------------------------------------------------------------------------
class MechAttendanceCalendarController(http.Controller):

    @http.route('/api/mech/employee/attendance/today', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def attendance_today(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error

        tz_name = employee._get_tz() or 'UTC'
        today = pytz.utc.localize(fields.Datetime.now()).astimezone(pytz.timezone(tz_name)).date()
        day = today
        date_str = str(kw.get('date') or '').strip()
        if date_str:
            try:
                day = datetime.strptime(date_str, '%Y-%m-%d').date()
            except ValueError:
                return _response(False, 400, {'message': "date must be in YYYY-MM-DD format"})

        cal = _EmployeeCalendar(employee, day, day)
        return _response(True, 200, {
            'message': "Attendance fetched successfully",
            'employee': _employee_info(employee, tz_name),
            'today': today.isoformat(),
            'graceMinutes': cal.grace,
            'attendance': cal.day_data(day),
            'legend': _legend(),
        })

    @http.route('/api/mech/employee/attendance/monthly', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def attendance_monthly(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error

        tz_name = employee._get_tz() or 'UTC'
        today = pytz.utc.localize(fields.Datetime.now()).astimezone(pytz.timezone(tz_name)).date()
        first, error = _parse_month(kw, today)
        if error:
            return error
        last = first.replace(day=pycalendar.monthrange(first.year, first.month)[1])

        cal = _EmployeeCalendar(employee, first, last)
        days = [cal.day_data(day) for day in _days(first, last)]

        prev_month = (first - timedelta(days=1)).replace(day=1)
        next_month = last + timedelta(days=1)
        return _response(True, 200, {
            'message': "Monthly attendance fetched successfully",
            'employee': _employee_info(employee, tz_name),
            'month': first.strftime('%Y-%m'),
            'monthLabel': first.strftime('%B %Y'),
            'startDate': first.isoformat(),
            'endDate': last.isoformat(),
            'today': today.isoformat(),
            'firstWeekday': first.weekday(),      # 0 = Monday, to place day 1 in the calendar grid
            'previousMonth': prev_month.strftime('%Y-%m'),
            'nextMonth': next_month.strftime('%Y-%m'),
            'graceMinutes': cal.grace,
            'schedules': cal.schedules_used(),
            'summary': _summary(days),
            'days': days,
            'legend': _legend(),
        })

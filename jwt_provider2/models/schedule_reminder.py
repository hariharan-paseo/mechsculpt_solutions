# -*- coding: utf-8 -*-
"""
Check-in / check-out reminders (new in 20.0.1.15.0).

A scheduled action (Settings > Technical > Scheduled Actions > "Mobile App: check-in / check-out
reminders") runs every minute. For every employee who has a registered phone (and has not switched
notifications off in the app) it looks at today's working schedule:

    LEAD minutes before the shift starts    push "Check-in reminder"
    LEAD minutes before the shift ends      push "Check-out reminder"

LEAD is the system parameter  mech.reminder_lead_minutes  (default 5).
The whole feature can be stopped with  mech.reminders_enabled = False  (or by archiving the action).

A reminder is sent once per employee, day and kind (mech.mobile.notification.dedupe_key), also when
the scheduled action runs a little late. It is NOT sent when
    * the schedule is flexible / has no fixed times, or today is a week off, public holiday or leave
    * check-in: the employee already checked in today
    * check-out: the employee is not checked in (never checked in, or already checked out)
The time is read in the employee's own time zone. Texts follow the language picked in the app.
"""
import logging
from datetime import datetime, time, timedelta

import pytz

from odoo import api, fields, models

_logger = logging.getLogger(__name__)

ENABLED_PARAM = 'mech.reminders_enabled'
LEAD_PARAM = 'mech.reminder_lead_minutes'
DEFAULT_LEAD_MINUTES = 5


def reminder_due(local_now, tz, day, hour, lead_minutes):
    """True from ``lead_minutes`` before the float ``hour`` (e.g. 9.5 = 09:30) of ``day`` until that time.

    The window starts exactly at (time - lead) and ends at the time itself, so a scheduled action that
    runs late still sends the reminder, but never after the shift has started / ended.
    Returns (due, local datetime of the event).
    """
    event = tz.localize(datetime.combine(day, time.min) + timedelta(hours=hour))
    return event - timedelta(minutes=lead_minutes) <= local_now < event, event


def clock_text(local_dt):
    """09:05 -> "9:05 AM", 18:00 -> "6:00 PM"."""
    return local_dt.strftime('%I:%M %p').lstrip('0')


class MechScheduleReminder(models.AbstractModel):
    _name = 'mech.schedule.reminder'
    _description = 'Check-in / check-out reminders'

    # ---- schedule of the day ---------------------------------------------------------
    @api.model
    def _shift_bounds(self, employee, day, cache):
        """(start_hour, end_hour) of the working schedule on ``day``, or None (flexible / week off)."""
        calendar = employee._get_calendars(day).get(employee.id) or employee.resource_calendar_id
        if not calendar:
            return None
        calendar = calendar.sudo()
        key = (calendar.id, day)
        if key not in cache:
            bounds = None
            if not calendar._is_flexible():
                by_date = calendar._get_attendances_by_date(day, day)
                periods = (by_date.get(day) or self.env['resource.calendar.attendance']).filtered(
                    lambda a: a._is_work_period() and not a.duration_based)
                if periods:
                    bounds = (min(periods.mapped('hour_from')), max(periods.mapped('hour_to')))
            cache[key] = bounds
        return cache[key]

    # ---- the scheduled action --------------------------------------------------------
    @api.model
    def _cron_send_reminders(self):
        params = self.env['ir.config_parameter'].sudo()
        if not params.get_bool(ENABLED_PARAM, True):
            return
        lead = params.get_int(LEAD_PARAM, DEFAULT_LEAD_MINUTES) or DEFAULT_LEAD_MINUTES
        now = fields.Datetime.now()

        devices = self.env['mech.mobile.device'].sudo().search([])          # active phones only
        employees = devices.employee_id.filtered(lambda e: e.active and e.mobile_notifications_enabled)
        cache, sent = {}, 0
        for employee in employees:
            try:
                with self.env.cr.savepoint():
                    sent += self._remind_employee(employee, now, lead, cache)
            except Exception:
                _logger.exception("Shift reminder failed for employee %s (id %s)", employee.name, employee.id)
        if sent:
            _logger.info("Shift reminders: %d notification(s) sent", sent)

    @api.model
    def _remind_employee(self, employee, now, lead, cache):
        """Send the reminders due now for one employee. Returns how many were created."""
        employee = employee.sudo()
        tz = pytz.timezone(employee._get_tz() or 'UTC')
        local_now = pytz.utc.localize(now).astimezone(tz)
        day = local_now.date()

        bounds = self._shift_bounds(employee, day, cache)
        if not bounds:
            return 0
        start_hour, end_hour = bounds
        checkin_due, start_at = reminder_due(local_now, tz, day, start_hour, lead)
        checkout_due, end_at = reminder_due(local_now, tz, day, end_hour, lead)
        if not (checkin_due or checkout_due):
            return 0

        # only now the heavier checks (public holiday, leave, today's attendance)
        from ..controllers.api_attendance_calendar import _EmployeeCalendar
        data = _EmployeeCalendar(employee, day, day).day_data(day)
        if not data['isWorkingDay'] or data['onLeave']:
            return 0

        Notification = self.env['mech.mobile.notification'].sudo()
        created = 0
        if checkin_due and not data['hasAttendance']:
            created += bool(Notification._notify(
                employee, 'checkin_reminder',
                {'time': clock_text(start_at), 'date': day.isoformat()},
                deep_link='app://attendance',
                dedupe_key='checkin:%s' % day.isoformat()))
        if checkout_due and data['isCheckedIn']:
            created += bool(Notification._notify(
                employee, 'checkout_reminder',
                {'time': clock_text(end_at), 'date': day.isoformat()},
                deep_link='app://attendance',
                dedupe_key='checkout:%s' % day.isoformat()))
        return created

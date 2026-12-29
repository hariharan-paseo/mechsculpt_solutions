
import math
import re
from datetime import datetime, timedelta

from odoo import http, fields
from odoo.http import request

from .api_employee import _current_employee


def _response(success, status_code, data):
    return {
        'success': success,
        'statusCode': status_code,
        'data': data,
    }


# "Z", "+05:30", "+0800" or "+08" written after the time
_OFFSET = re.compile(r'(?<=\d:\d\d)(\.\d+)?\s*(Z|[+-]\d\d(?::?\d\d)?)$', re.IGNORECASE)


def _parse_datetime(value):
    """
    Accept ISO or common formats from mobile and return naive UTC, as Odoo stores it.

    A time without an offset is already UTC. A time with an offset, for example
    2026-12-29T09:00:00+08:00, is converted to UTC.
    """
    if not value:
        return False

    if isinstance(value, datetime):
        return value

    value = str(value).strip()
    offset = timedelta()
    match = _OFFSET.search(value)
    if match:
        zone = match.group(2).upper()
        if zone != 'Z':
            digits = zone[1:].replace(':', '')
            offset = timedelta(hours=int(digits[:2]), minutes=int(digits[2:] or 0))
            if zone[0] == '-':
                offset = -offset
        value = value[:match.start()]
    value = value.replace('T', ' ')

    for fmt in (
        '%Y-%m-%d %H:%M:%S',
        '%Y-%m-%d %H:%M',
        '%d-%m-%Y %H:%M:%S',
        '%d/%m/%Y %H:%M:%S',
    ):
        try:
            return datetime.strptime(value[:19], fmt) - offset
        except (ValueError, OverflowError):
            continue

    return False


def _to_coordinate(value, name, limit):
    """float(value) within +-limit, else a ValueError carrying the API message."""
    if isinstance(value, bool):
        raise ValueError('%s must be a number' % name)
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError('%s must be a number' % name)
    if not math.isfinite(number) or abs(number) > limit:
        raise ValueError('%s must be between -%d and %d' % (name, limit, limit))
    return number


def _parse_job_id(value):
    """
    Database id of the job order (account.analytic.account), sent as a JSON integer.

    Returns (job_id, error_message):
      - nothing sent (missing, null, false, "" or 0) -> (None, None)
      - positive integer                             -> (id, None)
      - anything else, including "12"                -> (None, 'message')
    """
    if value is None or value == '' or (isinstance(value, int) and value == 0):
        return None, None
    # bool is a subclass of int, so True has to be rejected explicitly
    if type(value) is not int or not 0 < value <= 2147483647:
        return None, 'job_id must be a positive integer'
    return value, None


def _parse_coordinates(kw):
    """
    Latitude / longitude sent by the app (both optional, but together).

    Accepted keys: latitude / longitude (also lat / lng / long).
    Returns (latitude, longitude, error_message):
      - nothing sent         -> (None, None, None)
      - valid pair           -> (lat, lng, None)
      - invalid / half pair  -> (None, None, 'message')
    """
    def pick(*names):
        for name in names:
            value = kw.get(name)
            if value not in (None, ''):
                return value
        return None

    raw_lat = pick('latitude', 'lat')
    raw_lng = pick('longitude', 'lng', 'long')

    if raw_lat is None and raw_lng is None:
        return None, None, None
    if raw_lat is None or raw_lng is None:
        return None, None, 'latitude and longitude must be sent together'

    try:
        return (_to_coordinate(raw_lat, 'latitude', 90),
                _to_coordinate(raw_lng, 'longitude', 180),
                None)
    except ValueError as exc:
        return None, None, str(exc)


class MechAttendanceAPI(http.Controller):

    @http.route(
        '/api/mech/attendance',
        type='jsonrpc',
        auth='public',
        methods=['POST'],
        csrf=False,
        cors='*',
    )
    def create_attendance(self, **kw):

        att_type = (kw.get('type') or 'check_in').strip().lower()
        check_in_type = (kw.get('check_in_type') or 'office').strip().lower()

        check_in_time = (
            kw.get('check_in_time')
            or kw.get('time')
            or kw.get('datetime')
        )

        if att_type not in ('check_in', 'check_out'):
            return _response(False, 400, {
                'message': 'type must be check_in or check_out'
            })

        # Validate check-in type
        allowed_check_in_types = (
            'customer_site',
            'office',
            'home',
        )

        if att_type == 'check_in' and check_in_type not in allowed_check_in_types:
            return _response(False, 400, {
                'message': 'Invalid check_in_type. Allowed values: customer_site, office, home'
            })

        # Optional job order (database id)
        job_id, job_error = _parse_job_id(kw.get('job_id'))
        if job_error:
            return _response(False, 400, {'message': job_error})

        # Optional GPS position of the check-in / check-out
        latitude, longitude, coord_error = _parse_coordinates(kw)
        if coord_error:
            return _response(False, 400, {'message': coord_error})

        # the employee comes from the access token only (email or PIN login)
        _record, employee, error = _current_employee(kw)
        if error:
            return _response(False, error.status_code, error.get_json()['data'])

        # Find job order by id, within the employee's company
        job = False

        if job_id:
            job = request.env['account.analytic.account'].sudo().browse(job_id).exists()

            if not job or (job.company_id and job.company_id != employee.company_id):
                return _response(False, 404, {
                    'message': 'Job order not found'
                })

        # Parse attendance datetime
        dt = _parse_datetime(check_in_time)

        if not dt:
            dt = fields.Datetime.now()

        Attendance = request.env['hr.attendance'].sudo()

        # ================= CHECK IN =================
        if att_type == 'check_in':

            open_att = Attendance.search([
                ('employee_id', '=', employee.id),
                ('check_out', '=', False),
            ], limit=1, order='check_in desc')

            if open_att:
                return _response(False, 409, {
                    'message': 'Employee already checked in',
                    'attendance_id': open_att.id,
                    'check_in': (
                        open_att.check_in.strftime('%Y-%m-%d %H:%M:%S')
                        if open_att.check_in else None
                    ),
                })

            vals = {
                'employee_id': employee.id,
                'check_in': dt,
                'job_id': job.id if job else False,
                'check_in_type': check_in_type,
            }
            if latitude is not None:
                # standard hr.attendance fields
                vals.update({'in_latitude': latitude, 'in_longitude': longitude})

            att = Attendance.create(vals)

            return _response(True, 200, {
                'message': 'Check-in created',
                'attendance_id': att.id,
                'employee_id': employee.id,
                'employee_name': employee.name,
                'type': 'check_in',
                'check_in': (
                    att.check_in.strftime('%Y-%m-%d %H:%M:%S')
                    if att.check_in else None
                ),
                'check_in_type': att.check_in_type,
                'job_id': att.job_id.id if att.job_id else None,
                'job_name': att.job_id.name if att.job_id else None,
                'latitude': att.in_latitude if latitude is not None else None,
                'longitude': att.in_longitude if latitude is not None else None,
            })

        # ================= CHECK OUT =================
        open_att = Attendance.search([
            ('employee_id', '=', employee.id),
            ('check_out', '=', False),
        ], limit=1, order='check_in desc')

        if not open_att:
            return _response(False, 404, {
                'message': 'No open check-in found for this employee'
            })

        write_vals = {
            'check_out': dt,
        }

        if job:
            write_vals['job_id'] = job.id

        if latitude is not None:
            # standard hr.attendance fields
            write_vals.update({'out_latitude': latitude, 'out_longitude': longitude})

        open_att.write(write_vals)

        return _response(True, 200, {
            'message': 'Check-out updated',
            'attendance_id': open_att.id,
            'employee_id': employee.id,
            'employee_name': employee.name,
            'type': 'check_out',
            'check_in': (
                open_att.check_in.strftime('%Y-%m-%d %H:%M:%S')
                if open_att.check_in else None
            ),
            'check_out': (
                open_att.check_out.strftime('%Y-%m-%d %H:%M:%S')
                if open_att.check_out else None
            ),
            'check_in_type': open_att.check_in_type,
            'job_id': open_att.job_id.id if open_att.job_id else None,
            'job_name': open_att.job_id.name if open_att.job_id else None,
            'latitude': open_att.out_latitude if latitude is not None else None,
            'longitude': open_att.out_longitude if latitude is not None else None,
        })

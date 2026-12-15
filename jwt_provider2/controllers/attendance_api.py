
from datetime import datetime

from odoo import http, fields
from odoo.http import request


def _response(success, status_code, data):
    return {
        'success': success,
        'statusCode': status_code,
        'data': data,
    }


def _parse_datetime(value):
    """Accept ISO or common formats from mobile."""
    if not value:
        return False

    if isinstance(value, datetime):
        return value

    value = str(value).strip().replace('T', ' ').replace('Z', '')

    for fmt in (
        '%Y-%m-%d %H:%M:%S',
        '%Y-%m-%d %H:%M',
        '%d-%m-%Y %H:%M:%S',
        '%d/%m/%Y %H:%M:%S',
    ):
        try:
            return datetime.strptime(value[:19], fmt)
        except ValueError:
            continue

    return False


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

        emp_pin = (kw.get('emp_pin') or '').strip()
        att_type = (kw.get('type') or 'check_in').strip().lower()
        job_ref = (kw.get('job_id') or '').strip()
        check_in_type = (kw.get('check_in_type') or 'office').strip().lower()

        check_in_time = (
            kw.get('check_in_time')
            or kw.get('time')
            or kw.get('datetime')
        )

        if not emp_pin:
            return _response(False, 400, {
                'message': 'emp_pin is required'
            })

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

        # Find employee
        Employee = request.env['hr.employee'].sudo()

        employee = Employee.search([
            '|',
            ('pin', '=', emp_pin),
            ('barcode', '=', emp_pin),
        ], limit=1)

        if not employee:
            return _response(False, 404, {
                'message': 'Employee not found for this PIN'
            })

        # Find job order
        job = False

        if job_ref:
            Job = request.env['account.analytic.account'].sudo()
            job = Job.search([
                ('name', '=', job_ref),
            ], limit=1)

            if not job:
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
        })

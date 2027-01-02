# -*- coding: utf-8 -*-
"""
MechSculpt ESS - Employee PIN login (single Odoo user licence)

Employees do NOT have their own Odoo user. They log in from the mobile app with
company + PIN (standard hr.employee "pin" field). The backend then logs in as the
one licensed Odoo user (the "API user", admin by default) and issues an access
token that remembers which employee logged in.

POST /api/mech/employee/login           body {"company_id": 1, "pin": "1234", "remember_me": true}
POST /api/mech/employee/login/email     body {"email": "ravi@x.com", "password": "...", "company_id": 1, "remember_me": true}
GET  /api/mech/employee/profile         header  Authorization: Bearer <accessToken>
GET  /api/mech/employee/avatar          Bearer: profile photo (JPG 256 px), 404 -> show initials
POST /api/mech/employee/logout          header  Authorization: Bearer <accessToken>

POST /api/mech/employee/pin/forgot             body {"company_id": 1, "contact": "ravi@x.com or 9876543210"}
POST /api/mech/employee/password/forgot        body {"email": "ravi@x.com", "company_id": 1}
POST /api/mech/employee/pin/change             Bearer + {"current_pin": "1234", "new_pin": "5678", "confirm_pin": "5678"}
POST /api/mech/employee/account/delete-request Bearer + {"reason": "..."}
POST /api/mech/employee/permission-request     Bearer + {"date": "2026-11-27", "start_time": "14:00", "end_time": "15:30", "reason": "...", "job_id": 12}
POST /api/mech/employee/break-request          Bearer + same body as permission
POST /api/mech/employee/contact-hr             Bearer + {"reason": "..."}
GET  /api/mech/employee/requests               Bearer, ?type=permission&status=pending&page=1&limit=20

Forgot PIN / password, account deletion, permission, break and Contact HR create a request
for HR (Employees > Mobile App Requests). Approving a permission / break request
creates a timesheet (timesheet_type permission / break). Change PIN is applied
at once and logged there.

Every response: {"success": true/false, "statusCode": <code>, "data": {...}}
(same format as /api/mech/companies)

Which Odoo user the app logs in as:
    System parameter  jwt_provider2.api_user_id  = <res.users id>
    (Settings > Technical > System Parameters). If not set, the admin user
    (base.user_admin) is used.
"""
import base64
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytz

from odoo import http
from odoo.exceptions import ValidationError
from odoo.http import request
from odoo.tools.image import image_process
from odoo.tools.mimetypes import guess_mimetype
from odoo.tools.sql import escape_like_value

from .. import util
from ..models.access_token import token_hash
from .api_mech import (_response, _body, _json_api, _pagination, _page_info,
                       PIN_MAX_FAILURES, PIN_LOCK_SECONDS,
                       _company_display)

_logger = logging.getLogger(__name__)

API_USER_PARAM = 'jwt_provider2.api_user_id'
TOKEN_VALIDITY = util.ACCESS_TOKEN_VALIDITY          # 1 day (same as other jwt tokens)
TOKEN_VALIDITY_REMEMBER_ME = timedelta(days=30)      # same as /api/mech/login/pin

PIN_MIN_LENGTH = 4
PIN_MAX_LENGTH = 8
FORGOT_MAX_REQUESTS = 5       # forgot PIN/password calls allowed per IP in 15 minutes
REASON_MAX_LENGTH = 1000

_employee_pin_failures = {}   # (ip, company_id) -> times of wrong PINs (kept in memory)
_email_login_failures = {}    # (ip, email)      -> times of wrong passwords
_change_pin_failures = {}     # employee_id      -> times of wrong current PIN
_forgot_requests = {}         # ip               -> times of forgot PIN/password calls

GENERIC_FORGOT_MESSAGE = ("If your details match an employee record, your request has been sent to HR. "
                          "HR will contact you shortly")
PIN_TAKEN_MESSAGE = "This PIN is not available. Please choose a different PIN"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _to_bool(value):
    return value in (True, 1, '1', 'true', 'True', 'yes')


def _input(body, kw, *names):
    '''First non-empty value from the JSON body, then form/query parameters.'''
    for source in (body, kw):
        for name in names:
            value = source.get(name)
            if value not in (None, ''):
                return value
    return None


def _api_user():
    '''The one licensed Odoo user every employee login runs as.'''
    Users = request.env['res.users'].sudo()
    param = request.env['ir.config_parameter'].sudo().get_int(API_USER_PARAM)
    user = Users.browse(int(param)).exists() if str(param or '').isdigit() else Users
    if not user:
        user = request.env.ref('base.user_admin', raise_if_not_found=False) or Users
    return user.sudo() if user and user.sudo().active else Users


def _backend_login(user, company):
    '''
    Odoo login for this request as the API user, in the employee's company.

    /api/http/login does this through odoo.http.session.authenticate() with a
    login + password. Here no password is sent by the app (the employee PIN was
    already checked), so the request environment is switched to the API user
    directly. save_session=False on the route keeps it stateless: no cookie,
    no lasting session; the mobile app uses the access token for later calls.
    '''
    request.update_env(user=user.id, context=dict(
        request.env.context,
        allowed_company_ids=[company.id],
        lang=user.lang or request.env.context.get('lang'),
    ))
    return request.env.user


def _run_as_api_user(user, company):
    '''
    Run the rest of this request as the API user, in the employee's company.

    The mobile routes are auth='public', so without this every record the app
    creates or changes is stamped with the Public user. Nothing is saved in a
    session: it applies to this request only.
    '''
    request.update_env(user=user.id, context=dict(
        request.env.context,
        allowed_company_ids=[company.id],
    ))


def _use_api_user():
    '''For routes that also work without a token: don't write as the Public user.'''
    user = _api_user()
    if user:
        request.update_env(user=user.id)


SESSION_TOUCH_SECONDS = 5 * 60     # "last active" is saved at most this often


def _client_city():
    try:
        return request.geoip.city.name or False      # needs the GeoIP database on the server
    except Exception:
        return False


def _web_device_name(user_agent):
    ua = (user_agent or '').lower()
    for key, label in (('edg/', 'Edge'), ('opr/', 'Opera'), ('firefox', 'Firefox'), ('chrome', 'Chrome'),
                       ('crios', 'Chrome'), ('safari', 'Safari')):
        if key in ua:
            browser = label
            break
    else:
        return "Web"
    system = next((label for key, label in (('iphone', 'iPhone'), ('ipad', 'iPad'), ('android', 'Android'),
                                            ('windows', 'Windows'), ('mac os', 'Mac'), ('linux', 'Linux'))
                   if key in ua), None)
    return "Web · %s%s" % (browser, " on %s" % system if system else "")


def _session_info():
    '''Device details of a login: the X-Device-* headers of the app, else the browser.'''
    headers = request.httprequest.headers
    value = lambda name, size=64: (headers.get(name) or '').strip()[:size]
    platform = value('X-Device-Platform').lower()
    if platform not in ('ios', 'android'):
        platform = 'web'
    name = value('X-Device-Name')
    if not name:
        name = (_web_device_name(headers.get('User-Agent')) if platform == 'web'
                else {'ios': 'iPhone', 'android': 'Android phone'}[platform])
    return {
        'device_name': name,
        'platform': platform,
        'os_version': value('X-Device-OS') or False,
        'app_version': value('X-App-Version', 32) or False,
        'ip_address': request.httprequest.remote_addr,
        'city': _client_city(),
        'last_active': datetime.now(timezone.utc).replace(tzinfo=None),
    }


def _touch_session(record):
    '''Update "last active" after the request is committed, in its own short transaction.'''
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if record.last_active and (now - record.last_active).total_seconds() < SESSION_TOUCH_SECONDS:
        return
    registry, token_id = request.env.registry, record.id

    def touch():
        try:
            with registry.cursor() as cr:
                cr.execute("""UPDATE jwt_provider_access_token SET last_active = %s
                               WHERE id IN (SELECT id FROM jwt_provider_access_token WHERE id = %s
                                               FOR NO KEY UPDATE SKIP LOCKED)""", [now, token_id])
        except Exception:
            _logger.debug("last activity of session %s not saved", token_id, exc_info=True)

    request.env.cr.postcommit.add(touch)


def _unknown_token_error(token):
    '''401 for a token that is not (any more) in the table.'''
    revoked = request.env['mech.revoked.token'].sudo().search(
        [('token_hash', '=', token_hash(token)), ('expires', '>', datetime.now(timezone.utc).replace(tzinfo=None))],
        limit=1)
    if revoked:
        return _response(False, 401, {'message': "You were signed out from another device",
                                      'code': 'session_revoked'})
    return _response(False, 401, {'message': "Invalid access token. Please login again"})


def _create_employee_token(user, employee, remember_me, login_type='employee_pin'):
    now = datetime.now(timezone.utc)
    expires = now + (TOKEN_VALIDITY_REMEMBER_ME if remember_me else TOKEN_VALIDITY)
    token = util.sign_token({
        'user_id': user.id,
        'partner_id': user.partner_id.id,
        'employee_id': employee.id,
        'company_id': employee.company_id.id,
        'type': login_type,
        'jti': uuid.uuid4().hex,   # unique even if Sign In is tapped twice in one second
        'iat': int(now.timestamp()),
        'exp': int(expires.timestamp()),
    })
    request.env['jwt_provider.access_token'].sudo().create({
        'token': token,
        'user_id': user.id,
        'employee_id': employee.id,
        'company_id': employee.company_id.id,
        'expires': expires.replace(tzinfo=None),   # Odoo stores naive UTC
        **_session_info(),
    })
    return token, expires


def _request_token(kw):
    '''Bearer token from the Authorization header (or ?access_token=...).'''
    header = request.httprequest.headers.get('Authorization') or ''
    parts = header.split(' ', 1)
    if len(parts) == 2 and parts[0].lower() == 'bearer' and parts[1].strip():
        return parts[1].strip()
    return (kw.get('access_token') or kw.get('accessToken') or '').strip()


def _employee_token(kw):
    '''
    Validate the access token of this request.

    Returns (token_record, None) when valid, or (None, error_response).
    '''
    token = _request_token(kw)
    if not token:
        return None, _response(False, 401, {'message': "Access token is missing. Please login again"})

    record = request.env['jwt_provider.access_token'].sudo().search([('token', '=', token)], limit=1)
    if not record:
        return None, _unknown_token_error(token)
    if record.is_expired:
        return None, _response(False, 401, {'message': "Your session has expired. Please login again"})
    try:
        util.decode_token(token)   # signature + "exp" claim
    except jwt.ExpiredSignatureError:
        return None, _response(False, 401, {'message': "Your session has expired. Please login again"})
    except jwt.InvalidTokenError:
        return None, _response(False, 401, {'message': "Invalid access token. Please login again"})

    if not record.employee_id:
        return None, _response(False, 403, {'message': "This access token is not an employee login token"})

    user = _api_user()
    company = record.company_id
    if not user or company not in user.company_ids:
        _logger.error("Mobile API: API user is missing, archived or has no access to company %s", company.id)
        return None, _response(False, 503, {'message': "Mobile access is not set up yet. Please contact HR"})
    _run_as_api_user(user, company)
    # read the record again so it, and everything reached through it, uses the API user
    record = request.env['jwt_provider.access_token'].sudo().browse(record.id)
    _touch_session(record)
    return record, None


def _current_employee(kw):
    '''
    Token check + the employee is still active and in the same company.

    Returns (token_record, employee, None) or (None, None, error_response).
    '''
    record, error = _employee_token(kw)
    if error:
        return None, None, error
    employee = record.employee_id.sudo()
    if not employee.active:
        return None, None, _response(False, 403, {'message': "Your employee profile is archived. Please contact HR"})
    if employee.company_id != record.company_id:
        return None, None, _response(False, 403, {'message': "Your company has changed. Please login again"})
    return record, employee, None


def _too_many(store, key, max_hits, seconds=PIN_LOCK_SECONDS):
    '''Sliding-window counter kept in memory. True when key already hit max_hits.'''
    now = time.time()
    store[key] = [t for t in store.get(key, []) if now - t < seconds]
    return len(store[key]) >= max_hits


def _hit(store, key):
    store.setdefault(key, []).append(time.time())


def _issue_login(employee, company, remember_me, login_type):
    '''Shared by PIN and email login: API-user checks, token, response.'''
    user = _api_user()
    if not user:
        _logger.error("Employee login: API user (%s) is missing or archived", API_USER_PARAM)
        return _response(False, 503, {'message': "Mobile login is not set up yet. Please contact HR"})
    if company not in user.company_ids:
        _logger.error("Employee login: API user %s has no access to company %s", user.login, company.name)
        return _response(False, 403, {'message': "Mobile login is not enabled for this company. Please contact HR"})

    _backend_login(user, company)
    token, expires = _create_employee_token(user, employee, remember_me, login_type)
    _logger.info("Employee %s login: %s (id %s) in %s", login_type, employee.name, employee.id, company.name)

    return _response(True, 200, {
        'message': "Login successful",
        'accessToken': token,
        'tokenType': 'Bearer',
        'expiresAt': _iso(expires),
        'employee_id': employee.id,
        'employee_name': employee.name,
        'company_id': company.id,
        'company_name': company.name,
        'company_display_name': _company_display(company),
        # sign-in success screen (photo ring, name, "Signed in to {company} · {city}") - 20.0.1.8.0
        'employee': login_employee_data(employee),
    })


def _binary_bytes(value):
    '''Raw bytes of a binary field value: Odoo 20 returns a BinaryValue (raw content),
    older versions return the content base64 encoded.'''
    if not value:
        return b''
    if hasattr(value, 'content'):           # odoo.tools.BinaryValue (Odoo 20)
        return bytes(value.content)
    if isinstance(value, str):
        value = value.encode()
    return base64.b64decode(value)


def _initials(name):
    '''"Arun Kumar" -> "AK", "Ravi" -> "R" (shown in the circle when there is no photo).'''
    words = [w for w in str(name or '').replace('.', ' ').split() if w[:1].isalnum()]
    if not words:
        return None
    letters = words[0][0] + (words[-1][0] if len(words) > 1 else '')
    return letters.upper()


def _company_city(company):
    company = company.sudo()
    return company.city or (company.partner_id.city if company.partner_id else None) or None


def login_employee_data(employee):
    '''Employee block of the login responses (and Home): photo, name, initials, company, city.'''
    emp = employee.sudo()
    company = emp.company_id
    city = _company_city(company)
    has_photo = bool(emp.image_1920)
    return {
        'id': emp.id,
        'name': emp.name,
        'initials': _initials(emp.name),
        'hasPhoto': has_photo,
        # GET with the same Bearer token; 404 when there is no photo -> show the initials
        'photo_url': '/api/mech/employee/avatar' if has_photo else None,
        'job_title': emp.job_title or emp.job_id.name or None,
        'company_id': company.id,
        'company_name': company.name,
        'company_country': company.country_id.name or None,
        'company_display_name': _company_display(company),
        'city': city,
        'signedInLabel': "Signed in to %s" % _company_display(company),
    }


def _create_request(employee, request_type, reason=None, contact=None, **extra):
    # forgot PIN / password come in without a token, so choose the API user here too
    Request = request.env['mech.mobile.request']
    user = _api_user()
    if user:
        Request = Request.with_user(user)
    return Request.sudo().create({
        'request_type': request_type,
        'employee_id': employee.id,
        'company_id': employee.company_id.id,
        'reason': (reason or '').strip() or False,
        'contact': contact or False,
        'ip_address': request.httprequest.remote_addr,
        **extra,
    })


def _pending_request(employee, request_type):
    return request.env['mech.mobile.request'].sudo().search([
        ('employee_id', '=', employee.id),
        ('request_type', '=', request_type),
        ('state', '=', 'pending'),
    ], limit=1)


TIME_REQUEST_TYPES = ('permission', 'break')
REQUEST_TYPE_VALUES = ('forgot_pin', 'forgot_password', 'change_pin', 'account_deletion',
                       'permission', 'break', 'contact_hr')
STATUS_VALUES = ('pending', 'done', 'rejected')


ACCOUNT_DELETION_SLA_WORKING_DAYS = 7     # "7 working days" on the app, notification and web page


def _add_working_days(day, count):
    while count > 0:
        day += timedelta(days=1)
        if day.weekday() < 5:
            count -= 1
    return day


def _request_data(req):
    data = {
        'requestId': req.id,
        'requestRef': req.reference or ('HR-%04d' % req.id),
        'requestType': req.request_type,
        'status': req.state,
        'requestedAt': _iso(req.create_date),
    }
    if req.request_type == 'account_deletion':
        requested = (req.create_date or datetime.now()).date()
        data.update({
            'slaWorkingDays': ACCOUNT_DELETION_SLA_WORKING_DAYS,
            'expectedBy': _add_working_days(requested, ACCOUNT_DELETION_SLA_WORKING_DAYS).isoformat(),
            'processedAt': _iso(req.processed_date) if req.processed_date else None,
        })
    if req.request_type in TIME_REQUEST_TYPES:
        tz = pytz.timezone(req.employee_id.tz or 'UTC')
        local = lambda dt: pytz.utc.localize(dt).astimezone(tz) if dt else None
        start, end = local(req.start_datetime), local(req.end_datetime)
        data.update({
            'date': req.date.isoformat() if req.date else None,
            'startTime': start.strftime('%H:%M') if start else None,
            'endTime': end.strftime('%H:%M') if end else None,
            'hours': round(req.hours, 2),
            'reason': req.reason or None,
            'job_id': req.job_id.id or None,
            'job_name': req.job_id.name or None,
            'project_id': req.project_id.id or None,
            'project_name': req.project_id.name or None,
            'hrNote': req.hr_note or None if req.state != 'pending' else None,
            'processedAt': _iso(req.processed_date) if req.processed_date else None,
        })
    elif req.request_type == 'contact_hr':
        data.update({
            'reason': req.reason or None,
            'hrNote': req.hr_note or None if req.state != 'pending' else None,
            'processedAt': _iso(req.processed_date) if req.processed_date else None,
        })
    return data


def _parse_local_range(employee, date_str, start_str, end_str):
    '''
    "2026-11-27", "14:00", "15:30" in the employee's time zone -> (start_utc, end_utc)
    naive datetimes for Odoo. Returns (start, end, None) or (None, None, error_response).
    '''
    try:
        day = datetime.strptime(date_str, '%Y-%m-%d').date()
    except ValueError:
        return None, None, _response(False, 400, {'message': "date must be in YYYY-MM-DD format"})
    try:
        start_t = datetime.strptime(start_str, '%H:%M').time()
        end_t = datetime.strptime(end_str, '%H:%M').time()
    except ValueError:
        return None, None, _response(False, 400, {'message': "start_time and end_time must be in HH:MM (24-hour) format"})
    if end_t <= start_t:
        return None, None, _response(False, 400, {'message': "End time must be after start time"})
    tz = pytz.timezone(employee.tz or 'UTC')
    to_utc = lambda t: tz.localize(datetime.combine(day, t)).astimezone(pytz.utc).replace(tzinfo=None)
    return to_utc(start_t), to_utc(end_t), None


def _valid_pin(pin):
    return pin.isdigit() and PIN_MIN_LENGTH <= len(pin) <= PIN_MAX_LENGTH


def _digits(value):
    return ''.join(ch for ch in str(value or '') if ch.isdigit())


def _find_employee_for_reset(company, contact):
    '''
    Active employee of `company` whose work email, private email or mobile
    number matches what was typed in the app. Returns an empty recordset if
    nothing (or more than one employee) matches.
    '''
    Employee = request.env['hr.employee'].sudo()
    if '@' in contact:
        value = escape_like_value(contact.lower())
        domain = [('company_id', '=', company.id), ('work_email', '=ilike', value)]
        employees = Employee.search(domain, limit=2)
        if not employees and 'private_email' in Employee._fields:
            employees = Employee.search(
                [('company_id', '=', company.id), ('private_email', '=ilike', value)], limit=2)
        return employees if len(employees) == 1 else Employee

    digits = _digits(contact)
    if len(digits) < 7:
        return Employee
    tail = digits[-10:]
    candidates = Employee.search([('company_id', '=', company.id), ('mobile_phone', '!=', False)])
    matches = candidates.filtered(lambda e: _digits(e.mobile_phone)[-10:] == tail)
    return matches if len(matches) == 1 else Employee


def _set_new_pin(employee, new_pin, confirm_pin, current_pin=None):
    '''Validate and save a new PIN. Returns an error response or None.'''
    if not _valid_pin(new_pin):
        return _response(False, 400, {'message': "New PIN must be %d to %d digits"
                                                 % (PIN_MIN_LENGTH, PIN_MAX_LENGTH)})
    if new_pin != confirm_pin:
        return _response(False, 400, {'message': "New PIN and confirm PIN do not match"})
    if current_pin is not None and new_pin == current_pin:
        return _response(False, 400, {'message': "New PIN must be different from your current PIN"})
    taken = request.env['hr.employee'].sudo().search([
        ('id', '!=', employee.id),
        ('company_id', '=', employee.company_id.id),
        ('pin', '=', new_pin),
    ], limit=1)
    if taken:
        return _response(False, 409, {'message': PIN_TAKEN_MESSAGE})
    try:
        with request.env.cr.savepoint():
            employee.sudo().write({'pin': new_pin})
    except ValidationError:
        # never pass the constraint text on: it names the other employee
        return _response(False, 409, {'message': PIN_TAKEN_MESSAGE})
    return None


def _iso(dt):
    return dt.strftime('%Y-%m-%dT%H:%M:%SZ') if dt else None


def _m2o(record):
    return {'id': record.id, 'name': record.display_name} if record else None


def _field(record, name):
    '''Read a field only if it exists in this database (some depend on other apps).'''
    if name not in record._fields:
        return None
    value = record[name]
    if hasattr(value, '_name'):          # many2one
        return _m2o(value)
    if isinstance(value, (datetime,)):
        return _iso(value)
    if hasattr(value, 'isoformat'):      # date
        return value.isoformat()
    return value or None


def _blood_group(employee):
    """"O+" ... from the employee form (paseo_ms_hrms), None when not filled."""
    employee = employee.sudo()
    value = employee.hrms_blood_group
    return dict(employee._fields['hrms_blood_group'].selection).get(value) if value else None


def _employee_data(employee):
    image = employee.image_128
    return {
        'id': employee.id,
        'name': employee.name,
        'registrationNumber': _field(employee, 'registration_number'),
        'badgeId': _field(employee, 'barcode'),
        'jobTitle': _field(employee, 'job_title'),
        'jobPosition': _field(employee, 'job_id'),
        'department': _field(employee, 'department_id'),
        'manager': _field(employee, 'parent_id'),
        'coach': _field(employee, 'coach_id'),
        'workEmail': _field(employee, 'work_email'),
        'workPhone': _field(employee, 'work_phone'),
        'mobilePhone': _field(employee, 'mobile_phone'),
        'workLocation': _field(employee, 'work_location_id'),
        'blood_group': _blood_group(employee),
        'company': {'id': employee.company_id.id, 'name': employee.company_id.name},
        # base64, 128px. Odoo 20 returns binary fields as raw BinaryValue: encode it (it used to
        # be sent as-is, which made this route fail for employees with a photo).
        'image': base64.b64encode(_binary_bytes(image)).decode() if image else None,
    }


# ---------------------------------------------------------------------------
# controller
# ---------------------------------------------------------------------------
class MechEmployeeController(http.Controller):

    @http.route('/api/mech/employee/login', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def employee_login(self, **kw):
        body = _body()
        company_id = str(_input(body, kw, 'company_id', 'companyId') or '').strip()
        pin = str(_input(body, kw, 'pin', 'employee_pin', 'employeePin') or '').strip()
        remember_me = _to_bool(_input(body, kw, 'remember_me', 'rememberMe'))

        if not company_id and not pin:
            return _response(False, 400, {'message': "Please select your company and enter your PIN"})
        if not company_id.isdigit():
            return _response(False, 400, {'message': "Please select a valid company"})
        if not pin:
            return _response(False, 400, {'message': "Please enter your PIN"})
        if not pin.isdigit():
            return _response(False, 400, {'message': "PIN must contain digits only"})

        company = request.env['res.company'].sudo().browse(int(company_id)).exists()
        if not company or not company.active:
            return _response(False, 404, {'message': "Company not found"})

        # stop scripts from trying every possible PIN
        key = (request.httprequest.remote_addr, company.id)
        now = time.time()
        _employee_pin_failures[key] = [t for t in _employee_pin_failures.get(key, [])
                                       if now - t < PIN_LOCK_SECONDS]
        if len(_employee_pin_failures[key]) >= PIN_MAX_FAILURES:
            return _response(False, 429, {'message': "Too many wrong PINs. Please try again in 15 minutes"})

        employees = request.env['hr.employee'].sudo().search(
            [('company_id', '=', company.id), ('pin', '=', pin)], limit=2)   # active employees only
        if not employees:
            _employee_pin_failures[key].append(now)
            return _response(False, 401, {'message': "Invalid PIN for the selected company"})
        if len(employees) > 1:
            return _response(False, 409, {'message': "This PIN is used by more than one employee. Please contact HR"})
        _employee_pin_failures.pop(key, None)
        return _issue_login(employees, company, remember_me, 'employee_pin')

    # ------------------------------------------------------------------
    # 3. Employee email login
    # ------------------------------------------------------------------
    @http.route('/api/mech/employee/login/email', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def employee_login_email(self, **kw):
        body = _body()
        email = str(_input(body, kw, 'email', 'login', 'work_email', 'workEmail') or '').strip().lower()
        password = str(_input(body, kw, 'password') or '')
        company_id = str(_input(body, kw, 'company_id', 'companyId') or '').strip()
        remember_me = _to_bool(_input(body, kw, 'remember_me', 'rememberMe'))

        if not email or not password:
            return _response(False, 400, {'message': "Please enter your email and password"})
        if not util.is_valid_email(email):
            return _response(False, 400, {'message': "Please enter a valid email address"})
        if company_id and not company_id.isdigit():
            return _response(False, 400, {'message': "Please select a valid company"})

        key = (request.httprequest.remote_addr, email)
        if _too_many(_email_login_failures, key, PIN_MAX_FAILURES):
            return _response(False, 429, {'message': "Too many wrong attempts. Please try again in 15 minutes"})

        domain = [('work_email', '=ilike', escape_like_value(email))]   # active employees only
        if company_id:
            domain.append(('company_id', '=', int(company_id)))
        employees = request.env['hr.employee'].sudo().search(domain, limit=2)

        if not employees:
            _hit(_email_login_failures, key)
            return _response(False, 401, {'message': "Invalid email or password"})
        if len(employees) > 1:
            if not company_id and len(employees.company_id) > 1:
                return _response(False, 409, {'message': "This email is used in more than one company. "
                                                         "Please select your company"})
            return _response(False, 409, {'message': "This email is used by more than one employee. Please contact HR"})

        employee = employees
        if not employee.sudo().mobile_password_hash:
            return _response(False, 403, {'message': "Email login is not set up for your account. "
                                                     "Please use PIN login or contact HR"})
        if not employee._mobile_check_password(password):
            _hit(_email_login_failures, key)
            return _response(False, 401, {'message': "Invalid email or password"})
        _email_login_failures.pop(key, None)

        company = employee.company_id
        if not company.active:
            return _response(False, 403, {'message': "Your company is not active. Please contact HR"})
        return _issue_login(employee, company, remember_me, 'employee_email')

    @http.route('/api/mech/employee/profile', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def employee_profile(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error

        # My Profile screen blocks (work details, contact, preferences, ...) - new in 20.0.1.7.0
        from .api_profile import profile_extras     # late import: api_profile imports this module
        return _response(True, 200, {
            'message': "Employee details fetched successfully",
            'employee': _employee_data(employee),
            'token': {
                'issuedAt': _iso(record.create_date),
                'expiresAt': _iso(record.expires),
            },
            **profile_extras(employee),
        })

    @http.route('/api/mech/employee/logout', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def employee_logout(self, **kw):
        token = _request_token(kw)
        if not token:
            return _response(False, 401, {'message': "Access token is missing"})
        record = request.env['jwt_provider.access_token'].sudo().search(
            [('token', '=', token), ('employee_id', '!=', False)], limit=1)
        if not record:
            return _unknown_token_error(token)
        # optional: the phone's push token, so no more pushes reach this phone (20.0.1.8.0)
        push_token = str(_input(_body(), kw, 'push_token', 'pushToken', 'fcm_token') or '').strip()
        if push_token:
            request.env['mech.mobile.device'].sudo().search([
                ('push_token', '=', push_token), ('employee_id', '=', record.employee_id.id)]).write({'active': False})
        record.with_context(mech_own_logout=True).unlink()
        return _response(True, 200, {'message': "Logged out successfully"})

    # ------------------------------------------------------------------
    # Profile photo for the sign-in success screen and the header avatar (20.0.1.8.0)
    # ------------------------------------------------------------------
    @http.route('/api/mech/employee/avatar', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def employee_avatar(self, **kw):
        '''JPG, 256 px. 404 (JSON) when the employee has no photo: the app shows the initials.'''
        record, employee, error = _current_employee(kw)
        if error:
            return error
        emp = employee.sudo()
        if not emp.image_1920:
            return _response(False, 404, {'message': "No profile photo", 'initials': _initials(emp.name)})
        raw = _binary_bytes(emp.image_256 or emp.image_1920)
        try:
            raw = image_process(raw, size=(256, 256), output_format='JPEG')
            mimetype = 'image/jpeg'
        except Exception:                       # e.g. an SVG uploaded as photo
            _logger.warning("Avatar of employee %s could not be converted to JPG", emp.id, exc_info=True)
            mimetype = guess_mimetype(raw, default='image/png')
        etag = '"%s-%s"' % (emp.id, int(emp.write_date.timestamp()) if emp.write_date else 0)
        if request.httprequest.headers.get('If-None-Match') == etag:
            return request.make_response(b'', status=304, headers=[('ETag', etag)])
        return request.make_response(raw, headers=[
            ('Content-Type', mimetype),
            ('Content-Length', str(len(raw))),
            ('Cache-Control', 'private, max-age=3600'),
            ('ETag', etag),
        ])

    # ------------------------------------------------------------------
    # 4. Forgot PIN request (not logged in)
    # ------------------------------------------------------------------
    @http.route('/api/mech/employee/pin/forgot', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def forgot_pin(self, **kw):
        body = _body()
        company_id = str(_input(body, kw, 'company_id', 'companyId') or '').strip()
        contact = str(_input(body, kw, 'contact', 'email', 'mobile', 'phone') or '').strip()
        reason = str(_input(body, kw, 'reason', 'note') or '')[:REASON_MAX_LENGTH]

        if not company_id.isdigit():
            return _response(False, 400, {'message': "Please select your company"})
        if not contact:
            return _response(False, 400, {'message': "Please enter your email or mobile number"})
        if '@' in contact and not util.is_valid_email(contact.lower()):
            return _response(False, 400, {'message': "Please enter a valid email address"})

        ip = request.httprequest.remote_addr
        if _too_many(_forgot_requests, ip, FORGOT_MAX_REQUESTS):
            return _response(False, 429, {'message': "Too many requests. Please try again in 15 minutes"})
        _hit(_forgot_requests, ip)

        company = request.env['res.company'].sudo().browse(int(company_id)).exists()
        if not company or not company.active:
            return _response(False, 404, {'message': "Company not found"})

        # Same answer whether or not the employee exists, so the API cannot be
        # used to find out who works here.
        employee = _find_employee_for_reset(company, contact)
        if employee and not _pending_request(employee, 'forgot_pin'):
            _create_request(employee, 'forgot_pin', reason, contact)
            _logger.info("Forgot PIN request: %s (id %s)", employee.name, employee.id)
        return _response(True, 200, {'message': GENERIC_FORGOT_MESSAGE})

    # ------------------------------------------------------------------
    # 5. Forgot password request (not logged in)
    # ------------------------------------------------------------------
    @http.route('/api/mech/employee/password/forgot', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def forgot_password(self, **kw):
        body = _body()
        email = str(_input(body, kw, 'email', 'login', 'work_email', 'workEmail') or '').strip().lower()
        company_id = str(_input(body, kw, 'company_id', 'companyId') or '').strip()
        reason = str(_input(body, kw, 'reason', 'note') or '')[:REASON_MAX_LENGTH]

        if not email:
            return _response(False, 400, {'message': "Please enter your email"})
        if not util.is_valid_email(email):
            return _response(False, 400, {'message': "Please enter a valid email address"})
        if company_id and not company_id.isdigit():
            return _response(False, 400, {'message': "Please select a valid company"})

        ip = request.httprequest.remote_addr
        if _too_many(_forgot_requests, ip, FORGOT_MAX_REQUESTS):
            return _response(False, 429, {'message': "Too many requests. Please try again in 15 minutes"})
        _hit(_forgot_requests, ip)

        domain = [('work_email', '=ilike', escape_like_value(email))]
        if company_id:
            domain.append(('company_id', '=', int(company_id)))
        employees = request.env['hr.employee'].sudo().search(domain, limit=2)

        if len(employees) == 1 and not _pending_request(employees, 'forgot_password'):
            _create_request(employees, 'forgot_password', reason, email)
            _logger.info("Forgot password request: %s (id %s)", employees.name, employees.id)
        return _response(True, 200, {'message': GENERIC_FORGOT_MESSAGE})

    # ------------------------------------------------------------------
    # 6. Change PIN (logged in) - applied at once, logged for HR
    # ------------------------------------------------------------------
    @http.route('/api/mech/employee/pin/change', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def change_pin(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error

        body = _body()
        current_pin = str(_input(body, kw, 'current_pin', 'currentPin', 'old_pin', 'oldPin') or '').strip()
        new_pin = str(_input(body, kw, 'new_pin', 'newPin') or '').strip()
        confirm_pin = str(_input(body, kw, 'confirm_pin', 'confirmPin') or new_pin).strip()

        if not current_pin or not new_pin:
            return _response(False, 400, {'message': "Please enter your current PIN and new PIN"})
        if not _valid_pin(new_pin):
            return _response(False, 400, {'message': "New PIN must be %d to %d digits"
                                                     % (PIN_MIN_LENGTH, PIN_MAX_LENGTH)})
        if new_pin != confirm_pin:
            return _response(False, 400, {'message': "New PIN and confirm PIN do not match"})
        if new_pin == current_pin:
            return _response(False, 400, {'message': "New PIN must be different from your current PIN"})

        if _too_many(_change_pin_failures, employee.id, PIN_MAX_FAILURES):
            return _response(False, 429, {'message': "Too many wrong PINs. Please try again in 15 minutes"})
        if not employee.pin or employee.pin != current_pin:
            _hit(_change_pin_failures, employee.id)
            return _response(False, 400, {'message': "Current PIN is incorrect"})
        _change_pin_failures.pop(employee.id, None)

        # saving the PIN signs out every other session (app and web), see hr.employee write
        error = _set_new_pin(employee.with_context(mech_keep_token=record.token), new_pin, confirm_pin, current_pin)
        if error:
            return error
        log = _create_request(employee, 'change_pin')
        log.write({'state': 'done', 'processed_date': log.create_date, 'hr_note': "Changed by the employee in the app"})
        _logger.info("Employee changed PIN: %s (id %s)", employee.name, employee.id)

        return _response(True, 200, {
            'message': "Your PIN has been changed. Other devices have been logged out",
            **_request_data(log),
        })

    # ------------------------------------------------------------------
    # 7. Account deletion request (logged in)
    # ------------------------------------------------------------------
    @http.route('/api/mech/employee/account/delete-request', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def account_deletion_request(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error

        body = _body()
        reason = str(_input(body, kw, 'reason', 'note') or '')[:REASON_MAX_LENGTH]

        pending = _pending_request(employee, 'account_deletion')
        if pending:
            return _response(False, 409, {
                'message': "You already have an account deletion request in progress",
                **_request_data(pending),
            })

        req = _create_request(employee, 'account_deletion', reason)
        _logger.info("Account deletion request: %s (id %s)", employee.name, employee.id)
        return _response(True, 200, {
            'message': "Your account deletion request %s has been sent to HR. It will be completed "
                       "within %d working days" % (req.reference or 'HR-%04d' % req.id,
                                                   ACCOUNT_DELETION_SLA_WORKING_DAYS),
            **_request_data(req),
        })

    # ------------------------------------------------------------------
    # 8. Permission / break request (logged in) -> HR approves -> timesheet
    # ------------------------------------------------------------------
    def _time_request(self, kw, request_type):
        record, employee, error = _current_employee(kw)
        if error:
            return error

        body = _body()
        date_str = str(_input(body, kw, 'date') or '').strip()
        start_str = str(_input(body, kw, 'start_time', 'startTime') or '').strip()
        end_str = str(_input(body, kw, 'end_time', 'endTime') or '').strip()
        reason = str(_input(body, kw, 'reason', 'note') or '')[:REASON_MAX_LENGTH]
        job_id = str(_input(body, kw, 'job_id', 'jobId') or '').strip()

        if not date_str or not start_str or not end_str:
            return _response(False, 400, {'message': "Please enter the date, start time and end time"})
        start, end, error = _parse_local_range(employee, date_str, start_str, end_str)
        if error:
            return error

        job = request.env['account.analytic.account'].sudo().browse()
        if job_id:
            if not job_id.isdigit():
                return _response(False, 400, {'message': "job_id must be a number"})
            job = job.browse(int(job_id)).exists()
            if not job or (job.company_id and job.company_id != employee.company_id):
                return _response(False, 404, {'message': "Job not found"})

        try:
            with request.env.cr.savepoint():
                req = _create_request(employee, request_type, reason, start_datetime=start,
                                      end_datetime=end, job_id=job.id or False)
        except ValidationError:
            return _response(False, 409, {'message': "This time overlaps another permission or break request"})

        label = "Permission" if request_type == 'permission' else "Break"
        _logger.info("%s request: %s (id %s) %s %s-%s", label, employee.name, employee.id, date_str, start_str, end_str)
        return _response(True, 200, {
            'message': "Your %s request has been sent to HR" % label.lower(),
            **_request_data(req),
        })

    @http.route('/api/mech/employee/permission-request', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def permission_request(self, **kw):
        return self._time_request(kw, 'permission')

    @http.route('/api/mech/employee/break-request', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def break_request(self, **kw):
        return self._time_request(kw, 'break')

    # ------------------------------------------------------------------
    # 8b. Contact HR (logged in) - a message with a reason for HR
    # ------------------------------------------------------------------
    @http.route('/api/mech/employee/contact-hr', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def contact_hr(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error

        body = _body()
        reason = str(_input(body, kw, 'reason', 'message', 'note') or '').strip()
        if not reason:
            return _response(False, 400, {'message': "Please enter the reason"})
        if len(reason) > REASON_MAX_LENGTH:
            return _response(False, 400, {'message': "Reason can be at most %d characters" % REASON_MAX_LENGTH})

        req = _create_request(employee, 'contact_hr', reason)
        _logger.info("Contact HR request: %s (id %s)", employee.name, employee.id)
        return _response(True, 200, {
            'message': "Your request has been sent to HR",
            **_request_data(req),
        })

    # ------------------------------------------------------------------
    # 9. My requests (logged in), with pagination
    # ------------------------------------------------------------------
    @http.route('/api/mech/employee/requests', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def my_requests(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        page, limit, offset, error = _pagination(kw)
        if error:
            return error

        req_type = str(kw.get('type') or '').strip()
        status = str(kw.get('status') or '').strip()
        if req_type and req_type not in REQUEST_TYPE_VALUES:
            return _response(False, 400, {'message': "type must be one of: %s" % ', '.join(REQUEST_TYPE_VALUES)})
        if status and status not in STATUS_VALUES:
            return _response(False, 400, {'message': "status must be one of: %s" % ', '.join(STATUS_VALUES)})

        domain = [('employee_id', '=', employee.id)]
        if req_type:
            domain.append(('request_type', '=', req_type))
        if status:
            domain.append(('state', '=', status))

        Request = request.env['mech.mobile.request'].sudo()
        total = Request.search_count(domain)
        requests_ = Request.search(domain, offset=offset, limit=limit)
        return _response(True, 200, {
            'requests': [_request_data(req) for req in requests_],
            'count': len(requests_),
            'pagination': _page_info(page, limit, total),
        })

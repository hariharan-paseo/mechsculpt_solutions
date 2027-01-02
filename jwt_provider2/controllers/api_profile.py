# -*- coding: utf-8 -*-
"""
MechSculpt ESS - My Profile screen (logged-in employee, Bearer token)

GET  /api/mech/employee/profile          (existing route) now also returns "workDetails", "contact",
                                          "preferences", "support" and "links" built here
GET  /api/mech/employee/preferences      notifications switch + language, with the languages to pick from
POST /api/mech/employee/preferences      {"notifications_enabled": false, "language": "ta_IN"}  (PATCH / PUT too)
PUT  /api/mech/employee/language         {"lang": "ta_IN"}  same route, for Profile > Language (en_US, ta_IN, hi_IN)

Work details: company · city, department, reports to (manager · job title), shift (from the working
schedule in effect this week), base location, date of joining (+ "6th year").
"""
import logging
from datetime import datetime, timedelta

from odoo import http
from odoo.http import request

from .api_mech import _response, _body, _json_api
from .api_employee import _current_employee, _input, _blood_group
from .api_ess_common import _local_today, _ordinal, _time12, _employee_code

_logger = logging.getLogger(__name__)

WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _field(record, name):
    return record[name] if name in record._fields else False


def _hhmm_to_12(text):
    if not text:
        return None
    hour, minute = (int(x) for x in text.split(':'))
    return _time12(datetime(2000, 1, 1, hour % 24, minute))


def _shift(employee, today):
    '''
    {"display": "9:00 AM – 6:00 PM · Mon–Sat", "days": [...]} from the working schedule in effect
    this week (Monday to Sunday), as the attendance calendar sees it.
    '''
    from .api_attendance_calendar import _EmployeeCalendar     # late import: avoids an import cycle
    monday = today - timedelta(days=today.weekday())
    sunday = monday + timedelta(days=6)
    try:
        cal = _EmployeeCalendar(employee, monday, sunday)
    except Exception:
        _logger.warning("Shift: working schedule of employee %s could not be read", employee.id, exc_info=True)
        return {'display': None, 'isFlexible': None, 'days': [], 'calendarName': None}

    days = []
    flexible = False
    calendar_name = None
    for offset in range(7):
        day = monday + timedelta(days=offset)
        schedule, _timed = cal.schedule_on(day)
        calendar_name = calendar_name or schedule.get('calendarName')
        flexible = flexible or schedule.get('isFlexible')
        days.append({
            'weekday': WEEKDAYS[offset],
            'isWorkingDay': bool(schedule.get('isWorkingDay')),
            'start': schedule.get('start'),
            'end': schedule.get('end'),
            'hours': schedule.get('scheduledHours'),
            'shiftName': schedule.get('shiftName'),
        })
    if flexible:
        return {'display': "Flexible hours", 'isFlexible': True, 'days': days, 'calendarName': calendar_name}

    # group consecutive weekdays with the same start / end: "9:00 AM – 6:00 PM · Mon–Sat"
    groups = []
    for index, d in enumerate(days):
        if not d['isWorkingDay'] or not d['start']:
            continue
        key = (d['start'], d['end'])
        if groups and groups[-1]['key'] == key and groups[-1]['last'] == index - 1:
            groups[-1]['last'] = index
        else:
            groups.append({'key': key, 'first': index, 'last': index})
    parts = []
    for g in groups:
        span = WEEKDAYS[g['first']] if g['first'] == g['last'] else '%s–%s' % (WEEKDAYS[g['first']], WEEKDAYS[g['last']])
        parts.append('%s – %s · %s' % (_hhmm_to_12(g['key'][0]), _hhmm_to_12(g['key'][1]), span))
    return {
        'display': '; '.join(parts) or None,
        'isFlexible': False,
        'days': days,
        'calendarName': calendar_name,
    }


def _mask_phone(phone):
    '''"+91 98765 43142" -> "+91 98••• ••142"'''
    if not phone:
        return None
    digits = ''.join(ch for ch in phone if ch.isdigit())
    if len(digits) < 6:
        return phone
    national = digits[-10:] if len(digits) >= 10 else digits
    country = digits[:-len(national)]
    masked = national[:2] + '•' * (len(national) - 5) + national[-3:]
    if len(national) == 10:
        masked = '%s %s' % (masked[:5], masked[5:])
    prefix = ('+%s ' % country) if country else ('+' if phone.strip().startswith('+') else '')
    return prefix + masked


def _joining(employee, today):
    emp = employee.sudo()
    joined = _field(emp, 'first_contract_date')
    if not joined and 'version_ids' in emp._fields:
        starts = [d for d in emp.version_ids.mapped('contract_date_start') if d]
        joined = min(starts) if starts else False
    if not joined:
        return {'date': None, 'display': None, 'completedYears': None, 'serviceYear': None}
    years = today.year - joined.year - ((today.month, today.day) < (joined.month, joined.day))
    years = max(years, 0)
    service_year = '%s year' % _ordinal(years + 1)
    return {
        'date': joined.isoformat(),
        'display': '%s · %s' % (joined.strftime('%d %b %Y'), service_year),
        'completedYears': years,
        'serviceYear': service_year,
    }


# Languages of the app (Profile > Language), in the order of the screen - 20.0.1.8.0.
# They can be picked even when the language is not installed in Odoo: the app has its own
# strings, and the server uses the code for push notification texts.
APP_LANGUAGES = [
    {'code': 'en_US', 'name': "English", 'shortName': "English", 'nativeName': "English", 'isDefault': True},
    {'code': 'ta_IN', 'name': "Tamil", 'shortName': "Tamil", 'nativeName': "தமிழ்", 'isDefault': False},
    {'code': 'hi_IN', 'name': "Hindi", 'shortName': "Hindi", 'nativeName': "हिन्दी", 'isDefault': False},
]
APP_LANGUAGE_CODES = [lang['code'] for lang in APP_LANGUAGES]


def _languages():
    return [dict(lang) for lang in APP_LANGUAGES]


def _preferences(employee):
    emp = employee.sudo()
    code = _field(emp, 'mobile_lang') or _field(emp, 'lang') or emp.company_id.partner_id.lang or 'en_US'
    app_lang = next((lang for lang in APP_LANGUAGES if lang['code'] == code), None)
    if app_lang:
        name = app_lang['shortName']
    else:
        lang = request.env['res.lang'].sudo().with_context(active_test=False).search([('code', '=', code)], limit=1)
        name = (lang.name or '').split(' (')[0] if lang else code
    enabled = emp.mobile_notifications_enabled if 'mobile_notifications_enabled' in emp._fields else True
    return {
        'notificationsEnabled': bool(enabled),
        'language': code,
        'lang': code,                  # same value, name used by the 7 Dec 2026 API list
        'languageName': name,
        'languageNativeName': app_lang['nativeName'] if app_lang else name,
    }


def profile_extras(employee):
    '''Extra blocks of /api/mech/employee/profile for the My Profile screen.'''
    emp = employee.sudo()
    today = _local_today(emp)
    company = emp.company_id
    manager = emp.parent_id
    shift = _shift(emp, today)
    joining = _joining(emp, today)
    city = company.city or (company.partner_id.city if company.partner_id else None)
    mobile = emp.mobile_phone or None
    role = ' · '.join(p for p in (emp.job_title or emp.job_id.name, emp.department_id.name) if p)
    return {
        'header': {
            'name': emp.name,
            'role': role or None,                       # "Service Engineer · Field Service"
            'code': _employee_code(emp),               # "EMP-0142"
            'bloodGroup': _blood_group(emp),
            'isActive': bool(emp.active),
        },
        'workDetails': {
            'company': {'id': company.id, 'name': company.name, 'city': city or None,
                        'display': ' · '.join(p for p in (company.name, city) if p)},
            'department': {'id': emp.department_id.id, 'name': emp.department_id.name}
            if emp.department_id else None,
            'reportsTo': {
                'id': manager.id, 'name': manager.name, 'jobTitle': manager.job_title or manager.job_id.name or None,
                'display': ' · '.join(p for p in (manager.name, manager.job_title or manager.job_id.name) if p),
            } if manager else None,
            'shift': shift,
            'baseLocation': {'id': emp.work_location_id.id, 'name': emp.work_location_id.name}
            if emp.work_location_id else None,
            'dateOfJoining': joining,
        },
        'contact': {
            'mobile': mobile,
            'mobileMasked': _mask_phone(mobile),
            'workPhone': emp.work_phone or None,
            'workEmail': emp.work_email or None,
        },
        'preferences': _preferences(emp),
        'support': {
            'label': "HR Desk",
            'contactHrEndpoint': '/api/mech/employee/contact-hr',
            'email': company.email or None,
            'phone': company.phone or None,
        },
        'links': {
            'payslips': '/api/mech/payslips/summary',
            'privacyPolicy': '/mobile/privacy-policy?company_id=%d' % company.id,
            'termsOfUse': '/mobile/terms-of-use?company_id=%d' % company.id,
            'accountDeletion': '/api/mech/employee/account/delete-request',
            'logout': '/api/mech/employee/logout',
        },
    }


# ---------------------------------------------------------------------------
# controller
# ---------------------------------------------------------------------------
class MechProfileController(http.Controller):

    @http.route('/api/mech/employee/preferences', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def get_preferences(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        return _response(True, 200, {
            'message': "Preferences fetched successfully",
            **_preferences(employee),
            'languages': _languages(),
        })

    @http.route(['/api/mech/employee/preferences', '/api/mech/employee/language'], type='http', auth='public',
                methods=['POST', 'PATCH', 'PUT'], csrf=False, cors='*', save_session=False)
    @_json_api
    def set_preferences(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        body = _body()
        vals = {}
        enabled = _input(body, kw, 'notifications_enabled', 'notificationsEnabled', 'notifications')
        if enabled is not None:
            if str(enabled).lower() not in ('true', 'false', '1', '0', 'yes', 'no'):
                return _response(False, 400, {'message': "notifications_enabled must be true or false"})
            vals['mobile_notifications_enabled'] = str(enabled).lower() in ('true', '1', 'yes')
        language = _input(body, kw, 'language', 'lang')
        if language is not None:
            code = str(language).strip()
            if code not in APP_LANGUAGE_CODES:
                lang = request.env['res.lang'].sudo().search([('code', '=', code), ('active', '=', True)], limit=1)
                if not lang:
                    return _response(False, 400, {'message': "Language must be one of: %s"
                                                             % ', '.join(APP_LANGUAGE_CODES)})
                code = lang.code
            vals['mobile_lang'] = code
        if not vals:
            return _response(False, 400, {'message': "Send notifications_enabled and/or language"})
        employee.sudo().write(vals)
        if vals.get('mobile_lang'):
            # push texts follow the app language
            request.env['mech.mobile.device'].sudo().search(
                [('employee_id', '=', employee.id)]).write({'lang': vals['mobile_lang']})
        _logger.info("Preferences of employee %s (id %s) changed from app: %s", employee.name, employee.id, vals)
        return _response(True, 200, {
            'message': "Preferences saved",
            **_preferences(employee),
        })

# -*- coding: utf-8 -*-
"""
MechSculpt ESS - login screen API (simple version)

GET  /api/ess/companies     company dropdown
POST /api/ess/login/pin     {"company_id": 1, "pin": "1234", "remember_me": true}
POST /api/ess/login/email   {"login": "ravi@mechsculpt.com", "password": "...", "remember_me": false}

Every response: {"success": true/false, "statusCode": 200, "data": {...}}
"""
import functools
import json
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone

import psycopg2

from odoo import http
from odoo.exceptions import AccessDenied
from odoo.http import request
from odoo.tools.sql import escape_like_value

from .. import util
from ..JwtRequest import jwt_request

_logger = logging.getLogger(__name__)

PIN_MAX_FAILURES = 10          # wrong PINs allowed from one IP for one company
PIN_LOCK_SECONDS = 15 * 60     # in 15 minutes; after that PIN login waits 15 minutes
_pin_failures = {}             # (ip, company_id) -> times of wrong PINs (kept in memory)

DEFAULT_PAGE_LIMIT = 20        # list APIs: items per page when "limit" is not sent
MAX_PAGE_LIMIT = 100           # list APIs: biggest "limit" a client may ask for


def _response(success, status_code, data):
    return request.make_json_response(
        {'success': success, 'statusCode': status_code, 'data': data},
        status=status_code,
    )


# ---------------------------------------------------------------------------
# pagination (shared by every list API)
# ---------------------------------------------------------------------------
def _pagination(kw):
    '''
    Read ?page=1&limit=20 from the query string.

    Returns (page, limit, offset, None) when valid, or (None, None, None, error_response).
    '''
    raw_page = str(kw.get('page') or '1').strip()
    raw_limit = str(kw.get('limit') or DEFAULT_PAGE_LIMIT).strip()
    if not raw_page.isdigit() or int(raw_page) < 1:
        return None, None, None, _response(False, 400, {'message': "page must be a number starting from 1"})
    if not raw_limit.isdigit() or not 1 <= int(raw_limit) <= MAX_PAGE_LIMIT:
        return None, None, None, _response(False, 400, {
            'message': "limit must be a number from 1 to %d" % MAX_PAGE_LIMIT})
    page, limit = int(raw_page), int(raw_limit)
    return page, limit, (page - 1) * limit, None


def _page_info(page, limit, total):
    total_pages = (total + limit - 1) // limit
    return {
        'page': page,
        'limit': limit,
        'total': total,
        'totalPages': total_pages,
        'hasNext': page < total_pages,
        'hasPrevious': page > 1,
    }


def _search_term(kw):
    return str(kw.get('q') or kw.get('search') or kw.get('keyword') or '').strip()


def _body():
    try:
        body = json.loads(request.httprequest.get_data(as_text=True) or '{}')
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _json_api(func):
    """Even an unexpected error answers in the same JSON format."""
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except (psycopg2.errors.SerializationFailure, psycopg2.errors.LockNotAvailable,
                psycopg2.errors.DeadlockDetected):
            raise                       # Odoo runs the request again
        except Exception:
            _logger.exception("ESS API error")
            request.env.cr.rollback()
            return _response(False, 500, {'message': "Something went wrong. Please try again"})
    return wrapper


def _create_token(user, employee, remember_me):
    """Same token as jwt_provider2 (same key, same token table). 30 days with Remember me."""
    now = datetime.now(timezone.utc)
    expires = now + (timedelta(days=30) if remember_me else timedelta(days=1))
    token = util.sign_token({
        'user_id': user.id,
        'partner_id': user.partner_id.id,
        'employee_id': employee.id,
        'company_id': employee.company_id.id,
        'jti': uuid.uuid4().hex,   # unique even if Sign In is tapped twice in one second
        'iat': int(now.timestamp()),
        'exp': int(expires.timestamp()),
    })
    jwt_request.save_token(token, user.id, expires)
    return token


def _company_display(company):
    """"Company name - Country" for the welcome screens; the name alone without a country."""
    company = company.sudo()
    return ' - '.join(p for p in (company.name, company.country_id.name) if p)


def _login_data(user, employee, token):
    from .api_employee import login_employee_data      # late import: api_employee imports this module
    return {
        'employee': login_employee_data(employee),
        'message': "Login successful",
        'accessToken': token,
        'id': user.id,
        'name': user.name,
        'email': user.email,
        'language': user.lang,
        'partner_id': user.partner_id.id,
        'employee_id': employee.id,
        'employee_name': employee.name,
        'company_id': employee.company_id.id,
        'company_name': employee.company_id.name,
        'company_display_name': _company_display(employee.company_id),
    }


class MechLoginController(http.Controller):

    def _company_page(self, kw, search=False):
        term = _search_term(kw) if search else ''
        page, limit, offset, error = _pagination(kw)
        if error:
            return error

        domain = [('name', 'ilike', term)] if term else []
        Company = request.env['res.company'].sudo()
        total = Company.search_count(domain)
        companies = Company.search(domain, offset=offset, limit=limit, order='name asc, id asc')

        base_url = request.httprequest.host_url.rstrip('/')
        data = {
            'companies': [{
                'id': company.id,
                'name': company.name,
                'country': company.country_id.name or None,
                'displayName': _company_display(company),
                'code': company.code or None,
                'logoUrl': '%s/web/binary/company_logo?company=%d' % (base_url, company.id),
                'email': company.email or None,
                'phone': company.phone or None,
                'city': company.city or None,
                # currency of expense claims for this company (also tells the app that
                # expense/create accepts company_id)
                'currency': {'code': company.currency_id.name, 'symbol': company.currency_id.symbol},
            } for company in companies],
            'count': len(companies),
            'pagination': _page_info(page, limit, total),
        }
        if term:
            data['search'] = term
        return _response(True, 200, data)

    @http.route('/api/mech/companies', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def companies(self, **kw):
        '''GET /api/mech/companies?page=1&limit=20'''
        return self._company_page(kw)

    @http.route('/api/mech/companies/search', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def companies_search(self, **kw):
        '''GET /api/mech/companies/search?q=mech&page=1&limit=20  (empty q = full list)'''
        return self._company_page(kw, search=True)

    @http.route('/api/mech/login/pin', type='jsonrpc', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    def login_pin(self, **kw):
        body = _body()
        company_id = str(body.get('company_id') or body.get('companyId') or '')
        pin = str(body.get('pin') or '')
        remember_me = (body.get('remember_me') or body.get('rememberMe')) in (True, 'true', 1, '1')
        if not company_id.isdigit() or not pin.isdigit():
            return _response(False, 400, {'message': "Please select your company and enter your PIN"})

        # stop scripts from trying all 10,000 PINs
        key = (request.httprequest.remote_addr, company_id)
        now = time.time()
        _pin_failures[key] = [t for t in _pin_failures.get(key, []) if now - t < PIN_LOCK_SECONDS]
        if len(_pin_failures[key]) >= PIN_MAX_FAILURES:
            return _response(False, 429, {'message': "Too many wrong PINs. Please try again in 15 minutes"})

        employees = request.env['hr.employee'].sudo().search(
            [('company_id', '=', int(company_id)), ('pin', '=', pin)], limit=2)
        if not employees:
            _pin_failures[key].append(now)
            return _response(False, 401, {'message': "Invalid PIN"})
        if len(employees) > 1:
            return _response(False, 409, {'message': "This PIN is used by more than one employee. Please contact HR"})

        user = employees.user_id
        if not user or not user.active:
            return _response(False, 403, {'message': "Your profile has no user account. Please contact HR"})
        if user.has_group('base.group_erp_manager') or user._mfa_url():
            return _response(False, 403, {'message': "Please use Email Login for this account"})

        token = _create_token(user, employees, remember_me)
        return _response(True, 200, _login_data(user, employees, token))

    @http.route('/api/mech/login/email', type='jsonrpc', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    def login_email(self,email=None,password=None, **kw):
        
        email = email
        password = password
        token = jwt_request.login(email, password)

        login = request.env['res.users'].sudo().search([('login', '=', email)])
        
        
        if not login or not password:
            return _response(False, 400, {'message': "Please enter your email or user ID and password"})

        Users = request.env['res.users'].sudo()
        value = escape_like_value(login)
        user = Users.search([('login', '=ilike', value)], limit=1) or Users.search([('email', '=ilike', value)], limit=1)
        if not user:
            return _response(False, 404, {'message': "You are not registered. Please contact HR"})

        try:
            # Odoo's own password check, including its lock after many wrong passwords
            auth = Users.authenticate({'type': 'password', 'login': user.login, 'password': password},
                                      {'interactive': True})
        except AccessDenied as e:
            message = "Invalid email or password" if str(e) == "Access Denied" else str(e)
            return _response(False, 401, {'message': message})

        user = Users.browse(auth['uid'])
        if user._mfa_url():
            return _response(False, 403, {'message': "Two-factor login is on for this account. Please contact HR"})

        employees = request.env['hr.employee'].sudo().search([('user_id', '=', user.id)])
        employee = employees.filtered(lambda e: e.company_id == user.company_id)[:1] or employees[:1]
        if not employee:
            return _response(False, 403, {'message': "No employee profile is linked to your account. Please contact HR"})

        token = _create_token(user, employee)
        return _response(True, 200, _login_data(user, employee, token))

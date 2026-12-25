"""
MechSculpt ESS - payslip download with an e-mailed code (new in 20.0.1.24.0), Bearer token

POST /api/mech/payslips/<id>/download-code          e-mails a 6-digit code to the work address
POST /api/mech/payslips/<id>/download-code/verify   {"code": "482913"} -> one-time link
GET  /api/mech/payslips/<id>/file?key=...           the PDF, once, within one minute
"""
import hashlib
import hmac
import logging
import math
import secrets
from datetime import timedelta

from markupsafe import Markup

from odoo import fields, http
from odoo.http import request

from .api_mech import _response, _body, _json_api
from .api_employee import _current_employee, _input, _iso, _to_bool
from .api_ess_common import _pdf_response
from .api_payslip import _find_slip, _slip_pdf, _slip_filename

_logger = logging.getLogger(__name__)

CODE_SECONDS = 300
RESEND_SECONDS = 30
MAX_ATTEMPTS = 3
LOCK_SECONDS = 15 * 60
LINK_SECONDS = 60


def _hash(*parts):
    secret = request.env['ir.config_parameter'].sudo().get_str('database.secret') or ''
    return hmac.new(secret.encode(), ':'.join(str(p) for p in parts).encode(), hashlib.sha256).hexdigest()


def _mask(email):
    '''arun@mechsculpt.com -> ar•••@mechsculpt.com'''
    name, _sep, domain = email.partition('@')
    return '%s•••@%s' % (name[:2 if len(name) > 2 else 1], domain)


def _guard(employee):
    '''The wrong-code counter, locked so that parallel guesses are counted one by one.'''
    Guard = request.env['mech.payslip.guard'].sudo()
    guard = Guard.search([('employee_id', '=', employee.id)], limit=1)
    if not guard:
        return Guard.create({'employee_id': employee.id})
    request.env.cr.execute("SELECT id FROM mech_payslip_guard WHERE id = %s FOR NO KEY UPDATE", [guard.id])
    if guard.locked_until and guard.locked_until <= fields.Datetime.now():
        guard.write({'locked_until': False, 'failures': 0})
    return guard


def _locked(guard):
    return _response(False, 423, {'message': "Too many attempts. Please try again later",
                                  'code': 'code_locked', 'lockedUntil': _iso(guard.locked_until)})


def _expired():
    return _response(False, 410, {'message': "This code is no longer valid. Please ask for a new code",
                                  'code': 'code_expired'})


def _send_code(employee, slip, email, code):
    company = employee.company_id.sudo()
    period = slip.date_to or slip.date_from
    month = period.strftime('%B %Y') if period else slip.name
    body = Markup(
        '<div style="font-size:14px;"><p>Dear %s,</p>'
        '<p>Your code to download the payslip for %s is</p>'
        '<p style="font-size:26px;font-weight:bold;letter-spacing:4px;">%s</p>'
        '<p>It is valid for %d minutes and can be used once. If you did not ask for it, please contact HR.</p>'
        '</div>') % (employee.name, month, code, CODE_SECONDS // 60)
    # sent at once and deleted afterwards, so the code does not stay in the database
    mail = request.env['mail.mail'].sudo().create({
        'subject': "Your payslip download code",
        'body_html': body,
        'email_from': company.email_formatted or request.env.ref('base.user_admin').email_formatted,
        'email_to': email,
        'auto_delete': True,
    })
    mail.send(raise_exception=True)


class MechPayslipCodeController(http.Controller):

    @http.route('/api/mech/payslips/<int:slip_id>/download-code', type='http', auth='public',
                methods=['POST'], csrf=False, cors='*', save_session=False)
    @_json_api
    def download_code(self, slip_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        slip, error = _find_slip(employee, slip_id)
        if error:
            return error
        guard = _guard(employee)
        if guard.locked_until:
            return _locked(guard)
        email = (employee.sudo().work_email or '').strip()
        if not email:
            return _response(False, 400, {'message': "No work e-mail is saved on your profile. Please contact HR"})
        Code = request.env['mech.payslip.code'].sudo()
        now = fields.Datetime.now()
        last = Code.search([('employee_id', '=', employee.id)], limit=1)
        if last:
            wait = math.ceil(RESEND_SECONDS - (now - last.sent_at).total_seconds())
            if wait > 0:
                return _response(False, 429, {
                    'message': "Please wait %d seconds before asking for a new code" % wait, 'resendIn': wait})

        code = '%06d' % secrets.randbelow(10 ** 6)
        try:
            with request.env.cr.savepoint():
                Code.search([('employee_id', '=', employee.id), ('usable', '=', True)]).write({'usable': False})
                Code.create({
                    'employee_id': employee.id,
                    'payslip_id': slip.id,
                    'code_hash': _hash(employee.id, slip.id, code),
                    'expires': now + timedelta(seconds=CODE_SECONDS),
                    'sent_at': now,
                })
                _send_code(employee, slip, email, code)
        except Exception:
            _logger.exception("Payslip code could not be e-mailed to employee %s", employee.id)
            return _response(False, 503, {'message': "The code could not be e-mailed. Please try again later"})
        return _response(True, 200, {
            'sentTo': _mask(email),
            'expiresIn': CODE_SECONDS,
            'resendIn': RESEND_SECONDS,
            'attemptsLeft': MAX_ATTEMPTS - guard.failures,
        })

    @http.route('/api/mech/payslips/<int:slip_id>/download-code/verify', type='http', auth='public',
                methods=['POST'], csrf=False, cors='*', save_session=False)
    @_json_api
    def verify_code(self, slip_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        slip, error = _find_slip(employee, slip_id)
        if error:
            return error
        guard = _guard(employee)
        if guard.locked_until:
            return _locked(guard)
        code = str(_input(_body(), kw, 'code') or '').strip()
        if not code:
            return _response(False, 400, {'message': "Please enter the code", 'code': 'invalid_code',
                                          'attemptsLeft': MAX_ATTEMPTS - guard.failures})

        now = fields.Datetime.now()
        hashed = _hash(employee.id, slip.id, code)
        Code = request.env['mech.payslip.code'].sudo()
        current = Code.search([('employee_id', '=', employee.id), ('payslip_id', '=', slip.id)], limit=1)
        if not current or not current.usable or current.expires <= now:
            return _expired()
        if not hmac.compare_digest(current.code_hash, hashed):
            # an older code of this payslip is "replaced", not a wrong guess
            if Code.search_count([('employee_id', '=', employee.id), ('payslip_id', '=', slip.id),
                                  ('code_hash', '=', hashed)], limit=1):
                return _expired()
            guard.failures += 1
            if guard.failures >= MAX_ATTEMPTS:
                guard.locked_until = now + timedelta(seconds=LOCK_SECONDS)
                current.usable = False
                return _locked(guard)
            left = MAX_ATTEMPTS - guard.failures
            return _response(False, 400, {
                'message': "Incorrect code. %d attempt%s left" % (left, '' if left == 1 else 's'),
                'code': 'invalid_code', 'attemptsLeft': left})

        key = secrets.token_urlsafe(32)
        expires = now + timedelta(seconds=LINK_SECONDS)
        current.write({'usable': False, 'key_hash': _hash('key', key), 'key_expires': expires, 'key_used': False})
        guard.failures = 0
        return _response(True, 200, {
            'downloadUrl': '/api/mech/payslips/%d/file?key=%s' % (slip.id, key),
            'expiresAt': _iso(expires),
        })

    @http.route('/api/mech/payslips/<int:slip_id>/file', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def payslip_file(self, slip_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        slip, error = _find_slip(employee, slip_id)
        if error:
            return error
        link = request.env['mech.payslip.code'].sudo().search([
            ('employee_id', '=', employee.id), ('payslip_id', '=', slip.id),
            ('key_hash', '=', _hash('key', str(kw.get('key') or '')))], limit=1)
        if not link or link.key_used or link.key_expires <= fields.Datetime.now():
            return _expired()
        pdf = _slip_pdf(slip)
        if not pdf:
            return _response(False, 503, {'message': "The salary slip is not available. Please contact HR"})
        link.key_used = True
        _logger.info("Payslip %s downloaded from app by %s (id %s)", slip.id, employee.name, employee.id)
        return _pdf_response(pdf, _slip_filename(slip, employee), download=_to_bool(kw.get('download')))

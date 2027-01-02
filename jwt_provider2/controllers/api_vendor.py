"""
MechSculpt ESS - vendors and employee master for the expense and overtime forms
(new in 20.0.1.24.0), Bearer token

GET  /api/mech/employees?q=&page=&limit=             active employees of the own company
GET  /api/mech/vendors?company_id=&q=&page=&limit=   vendors of one company
POST /api/mech/vendors                               {company_id, name, phone, gstin, email}
"""
import logging
import re

from odoo import http
from odoo.exceptions import UserError, ValidationError
from odoo.http import request

from .. import util
from .api_ess_common import _gst_status
from .api_mech import _response, _body, _json_api, _pagination, _page_info, _search_term
from .api_employee import _current_employee, _input, _to_bool
from .expense_api import _claim_company, _company_domain, _person_code

_logger = logging.getLogger(__name__)

GSTIN = re.compile(r'\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]')
NAME_MAX = 128


def _phone_key(phone, company):
    '''Digits without spaces and country code, for comparing two numbers.'''
    text = str(phone or '').strip()
    digits = re.sub(r'\D', '', text)
    code = str(company.country_id.phone_code or '')
    if text.startswith('00'):
        digits = digits[2:]
    if code and digits.startswith(code) and (text.startswith(('+', '00')) or len(digits) > 10):
        digits = digits[len(code):]
    return digits.lstrip('0')


def _vendor_data(partner):
    return {
        'id': partner.id,
        'name': partner.name,
        'city': partner.city or None,
        'phone': partner.phone or None,
        'gstin': partner.vat or None,
        'gst_status': partner.gst_status or None,
        'email': partner.email or None,
    }


def _vendor_domain(company):
    # employees become "suppliers" when expenses are reimbursed: they are not vendors
    employees = request.env['hr.employee'].sudo().with_context(active_test=False).search([])
    return [('supplier_rank', '>', 0),
            ('id', 'not in', employees.work_contact_id.ids)] + _company_domain(company)


def _vendor_company(employee, value):
    if value in (None, ''):
        return employee.company_id.sudo(), None
    company = _claim_company(value)
    if not company:
        return None, _response(False, 404, {'message': "Company not found"})
    return company, None


class MechVendorController(http.Controller):

    @http.route('/api/mech/employees', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def employees(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        page, limit, offset, error = _pagination(kw)
        if error:
            return error
        Employee = request.env['hr.employee'].sudo()
        domain = [('company_id', '=', employee.company_id.id), ('active', '=', True)]
        if _to_bool(kw.get('purchase_person')):     # expense screen: ticked Purchase Persons only
            domain.append(('is_purchase_person', '=', True))
        term = _search_term(kw)
        if term:
            names = [n for n in ('name', 'hrms_employee_no', 'registration_number') if n in Employee._fields]
            domain += ['|'] * (len(names) - 1) + [(n, 'ilike', term) for n in names]
        total = Employee.search_count(domain)
        records = Employee.search(domain, offset=offset, limit=limit, order='name, id')
        return _response(True, 200, {
            'employees': [{'id': e.id, 'name': e.name, 'code': _person_code(e),
                           'job_title': e.job_title or e.job_id.name or None} for e in records],
            'count': len(records),
            'pagination': _page_info(page, limit, total),
        })

    @http.route('/api/mech/vendors', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def vendors(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        page, limit, offset, error = _pagination(kw)
        if error:
            return error
        company, error = _vendor_company(employee, kw.get('company_id'))
        if error:
            return error
        Partner = request.env['res.partner'].sudo().with_company(company)
        domain = _vendor_domain(company)
        if kw.get('gst_status') not in (None, ''):
            gst_status = _gst_status(kw.get('gst_status'))
            if not gst_status:
                return _response(False, 400, {'message': "gst_status must be GST or NONGST"})
            domain.append(('gst_status', '=', gst_status))
        term = _search_term(kw)
        if term:
            digits = re.sub(r'\D', '', term)
            if len(digits) >= 4 and not re.search(r'[A-Za-z]', term):
                # phone numbers are saved with spaces: compare digits only
                ids = [p.id for p in Partner.search(domain + [('phone', '!=', False)])
                       if digits in re.sub(r'\D', '', p.phone)]
                domain += ['|', ('name', 'ilike', term), ('id', 'in', ids)]
            else:
                domain += ['|', ('name', 'ilike', term), ('phone', 'ilike', term)]
        total = Partner.search_count(domain)
        records = Partner.search(domain, offset=offset, limit=limit, order='name, id')
        return _response(True, 200, {
            'vendors': [_vendor_data(p) for p in records],
            'count': len(records),
            'pagination': _page_info(page, limit, total),
        })

    @http.route('/api/mech/vendors', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def create_vendor(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        body = _body()
        company, error = _vendor_company(employee, _input(body, kw, 'company_id'))
        if error:
            return error
        name = str(_input(body, kw, 'name') or '').strip()
        phone = str(_input(body, kw, 'phone') or '').strip()
        gstin = re.sub(r'\s+', '', str(_input(body, kw, 'gstin') or '')).upper()
        email = str(_input(body, kw, 'email') or '').strip()
        raw_status = _input(body, kw, 'gst_status')
        gst_status = _gst_status(raw_status)
        if raw_status not in (None, '') and not gst_status:
            return _response(False, 400, {'message': "gst_status must be GST or NONGST"})
        if not gst_status and gstin:
            gst_status = 'GST'
        if not name or not phone:
            return _response(False, 400, {'message': "Please enter the vendor name and phone number"})
        if len(name) > NAME_MAX:
            return _response(False, 400, {'message': "Name can be at most %d characters" % NAME_MAX})
        if not 6 <= len(_phone_key(phone, company)) <= 15:
            return _response(False, 400, {'message': "Please enter a valid phone number"})
        if email and not util.is_valid_email(email.lower()):
            return _response(False, 400, {'message': "Please enter a valid email address"})
        # the GSTIN format is Indian; other countries have their own registration numbers
        if gstin and company.country_id.code in (False, 'IN') and not GSTIN.fullmatch(gstin):
            return _response(False, 400, {'message': "Please enter a valid GSTIN"})

        Partner = request.env['res.partner'].sudo().with_company(company)
        vendors = Partner.search(_vendor_domain(company))
        key = _phone_key(phone, company)
        found = vendors.filtered(lambda p: (gstin and (p.vat or '').upper() == gstin)
                                 or (p.phone and _phone_key(p.phone, company) == key))[:1]
        if found:
            if gst_status and not found.gst_status:
                found.gst_status = gst_status
            elif gst_status and found.gst_status != gst_status and raw_status not in (None, ''):
                return _response(False, 409, {
                    'message': "%s is already saved as a %s vendor" % (found.name, found.gst_status),
                    'vendor': _vendor_data(found)})
            return _response(True, 200, {'vendor': _vendor_data(found), 'existing': True})

        try:
            with request.env.cr.savepoint():
                partner = Partner.create({
                    'name': name,
                    'phone': phone,
                    'vat': gstin or False,
                    'gst_status': gst_status or False,
                    'email': email or False,
                    'company_id': company.id,
                    'country_id': company.country_id.id,
                    'is_company': True,
                    'supplier_rank': 1,
                })
                partner.message_post(body="Vendor added from the mobile app by %s" % employee.name,
                                     subtype_xmlid='mail.mt_note')
        except (UserError, ValidationError) as exc:
            return _response(False, 400, {'message': str(exc)})
        _logger.info("Vendor %s added from app by %s (id %s)", partner.id, employee.name, employee.id)
        return _response(True, 200, {'vendor': _vendor_data(partner), 'existing': False})

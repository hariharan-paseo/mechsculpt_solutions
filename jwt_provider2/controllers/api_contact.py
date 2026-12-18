# -*- coding: utf-8 -*-
"""
Contacts (res.partner) for the "Contact person" picker of the RFQ screen.

GET /api/mech/contacts?page=1&limit=20[&q=vignesh][&type=person|company][&company_id=1]
GET /api/mech/contacts/<id>
    header  Authorization: Bearer <accessToken>   (employee login token)

Only active, customer-side contacts are listed: employees, internal users, the
companies' own records and archived contacts are left out. Contacts shared by all companies (no company set) and
contacts of the selected company (default: the employee's company) are returned.
"""
from odoo import http
from odoo.http import request

from .api_mech import _response, _json_api, _pagination, _page_info, _search_term
from .api_employee import _current_employee

CONTACT_TYPES = ('person', 'company')


# ---------------------------------------------------------------------------
# shared with api_crm
# ---------------------------------------------------------------------------
def _partner_phone(partner):
    return partner.phone or (partner.mobile if 'mobile' in partner._fields else False) or ''


def _contact_domain(company):
    Company = request.env['res.company'].sudo().with_context(active_test=False)
    # contacts of employees (archived employees and every company included)
    employees = request.env['hr.employee'].sudo().with_context(active_test=False).search([])
    employee_partners = employees.work_contact_id | employees.user_id.partner_id
    return [
        ('active', '=', True),                                 # no archived contacts
        '|', ('parent_id', '=', False), ('parent_id.active', '=', True),   # nor of an archived company
        ('id', 'not in', employee_partners.ids),               # not an employee
        ('employee', '=', False),
        ('company_id', 'in', [company.id, False]),
        ('partner_share', '=', True),                          # not an internal user
        ('id', 'not in', Company.search([]).partner_id.ids),   # not one of our companies
    ]


def _find_contact(partner_id, company):
    '''Active contact the app may use with this company. Returns (partner, error_response).'''
    if not str(partner_id).isdigit():
        return None, _response(False, 400, {'message': "partner_id must be a number"})
    partner = request.env['res.partner'].sudo().search(
        _contact_domain(company) + [('id', '=', int(partner_id))], limit=1)
    if not partner:
        return None, _response(False, 404, {'message': "Contact not found"})
    return partner, None


def _contact_data(partner):
    parent = partner.parent_id
    return {
        'id': partner.id,
        'name': partner.name,
        'displayName': partner.display_name,
        'isCompany': bool(partner.is_company),
        'parent': {'id': parent.id, 'name': parent.name} if parent else None,
        'function': partner.function or None,
        'email': partner.email or None,
        'phone': _partner_phone(partner) or None,
        'city': partner.city or None,
        'state': partner.state_id.name if partner.state_id else None,
        'company_id': partner.company_id.id or None,
    }


# ---------------------------------------------------------------------------
# controller
# ---------------------------------------------------------------------------
class MechContactAPI(http.Controller):

    @http.route('/api/mech/contacts', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def contacts(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        page, limit, offset, error = _pagination(kw)
        if error:
            return error

        term = _search_term(kw)
        contact_type = str(kw.get('type') or '').strip().lower()
        company_id = str(kw.get('company_id') or kw.get('companyId') or '').strip()
        if contact_type and contact_type not in CONTACT_TYPES:
            return _response(False, 400, {'message': "type must be person or company"})

        company = employee.company_id
        if company_id:
            if not company_id.isdigit():
                return _response(False, 400, {'message': "company_id must be a number"})
            company = request.env['res.company'].sudo().browse(int(company_id)).exists()
            if not company or company not in record.user_id.company_ids:
                return _response(False, 404, {'message': "Company not found"})

        Partner = request.env['res.partner'].sudo()
        domain = _contact_domain(company)
        if contact_type:
            domain.append(('is_company', '=', contact_type == 'company'))
        if term:
            fields_ = [f for f in ('complete_name', 'email', 'phone', 'mobile', 'ref', 'city')
                       if f in Partner._fields]
            domain += ['|'] * (len(fields_) - 1) + [(f, 'ilike', term) for f in fields_]

        total = Partner.search_count(domain)
        partners = Partner.search(domain, offset=offset, limit=limit, order='complete_name asc, id asc')

        data = {
            'contacts': [_contact_data(partner) for partner in partners],
            'count': len(partners),
            'pagination': _page_info(page, limit, total),
        }
        if term:
            data['search'] = term
        return _response(True, 200, data)

    @http.route('/api/mech/contacts/<int:partner_id>', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def contact_detail(self, partner_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        # any company the API user works in, so an RFQ of another company can show its contact
        Partner = request.env['res.partner'].sudo()
        partner = Partner.browse()
        for company in record.user_id.company_ids:
            partner = Partner.search(_contact_domain(company) + [('id', '=', partner_id)], limit=1)
            if partner:
                break
        if not partner:
            return _response(False, 404, {'message': "Contact not found"})
        return _response(True, 200, {
            'message': "Contact details fetched successfully",
            'contact': _contact_data(partner),
        })

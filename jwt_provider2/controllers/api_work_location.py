# -*- coding: utf-8 -*-
"""
Work locations configured in Odoo (Employees > Configuration > Work Locations).

GET /api/mech/work-locations?page=1&limit=20[&q=pune]
    header  Authorization: Bearer <accessToken>   (employee login token)

Only work locations of the logged-in employee's company are returned.
"""
from odoo import http
from odoo.http import request

from .api_mech import _response, _json_api, _pagination, _page_info, _search_term
from .api_employee import _current_employee


def _address(partner):
    if not partner:
        return None
    parts = [partner.street, partner.street2, partner.city,
             partner.state_id.name if partner.state_id else None,
             partner.zip, partner.country_id.name if partner.country_id else None]
    return ', '.join(p for p in parts if p) or None


def _default_job(location):
    """The Default Job Number of a work location, while it is still open and in the same company."""
    location = location.sudo()
    job = location.default_job_number_id
    if not job or job.state != 'draft' or (job.company_id and job.company_id != location.company_id):
        return job.browse()
    return job


def _work_location_data(location):
    job = _default_job(location)
    partner = location.address_id if 'address_id' in location._fields else None
    return {
        'id': location.id,
        'name': location.name,
        'type': location.location_type if 'location_type' in location._fields else None,
        'locationNumber': (location.location_number or None) if 'location_number' in location._fields else None,
        'company_id': location.company_id.id if location.company_id else None,
        'default_job_number': {'id': job.id, 'name': job.name} if job else None,
        'address_id': partner.id if partner else None,
        'address': _address(partner),
        'latitude': (partner.partner_latitude or None) if partner and 'partner_latitude' in partner._fields else None,
        'longitude': (partner.partner_longitude or None) if partner and 'partner_longitude' in partner._fields else None,
    }


class MechWorkLocationAPI(http.Controller):

    @http.route('/api/mech/work-locations', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def work_locations(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        page, limit, offset, error = _pagination(kw)
        if error:
            return error

        term = _search_term(kw)
        domain = [('company_id', 'in', [employee.company_id.id, False])]   # active ones only
        if term:
            domain.append(('name', 'ilike', term))

        Location = request.env['hr.work.location'].sudo()
        total = Location.search_count(domain)
        locations = Location.search(domain, offset=offset, limit=limit, order='name asc, id asc')

        data = {
            'work_locations': [_work_location_data(loc) for loc in locations],
            'count': len(locations),
            'pagination': _page_info(page, limit, total),
        }
        if term:
            data['search'] = term
        return _response(True, 200, data)

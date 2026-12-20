from odoo import http
from odoo.http import request

from .api_mech import (_response as _json_response, _json_api, _pagination, _page_info,
                       _search_term)
from .api_employee import _current_employee


def _response(success, status_code, data):
    return {
        'success': success,
        'statusCode': status_code,
        'data': data,
    }


class MechAPI(http.Controller):

    @http.route(
        '/api/mech/job_orders',
        type='jsonrpc',
        auth='public',
        methods=['POST'],
        csrf=False,
        cors='*',
    )
    def get_job_orders(self, **kw):

        domain = []

        if kw.get('partner_id'):
            domain.append(('partner_id', '=', int(kw['partner_id'])))

        if kw.get('log_company_id'):
            domain.append((
                'company_id',
                '=',
                int(kw['log_company_id'])
            ))

        limit = int(kw.get('limit') or 80)
        offset = int(kw.get('offset') or 0)

        JobOrder = request.env['account.analytic.account'].sudo()
        _draft_only(JobOrder, domain)

        orders = JobOrder.search(
            domain,
            limit=limit,
            offset=offset,
            order='create_date desc'
        )

        result = []

        for order in orders:
            partner = order.partner_id

            location = None
            if partner:
                parts = [
                    partner.city or '',
                    partner.state_id.name if partner.state_id else '',
                ]
                location = ', '.join(p for p in parts if p) or None

            result.append({
                'id': order.id,
                'name': order.name or None,
                'log_company_id': order.company_id.id if order.company_id else None,
                'partner_id': partner.id if partner else None,
                'partner_name': partner.name if partner else None,
                'date': order.create_date.strftime('%Y-%m-%d %H:%M:%S') if order.create_date else None,
                'location': location,
            })

        return _response(True, 200, {
            'job_orders': result,
            'count': len(result),
        })


# ---------------------------------------------------------------------------
# Job list / search with pagination (Bearer token from employee login)
#
# GET /api/mech/jobs?page=1&limit=20[&partner_id=7]
# GET /api/mech/jobs/search?q=JO-0012&page=1&limit=20[&partner_id=7]
#
# Only job orders of the logged-in employee's company are returned.
# Search looks in job name, reference code, customer name and customer city.
# ---------------------------------------------------------------------------
def _draft_only(JobOrder, domain):
    """Job numbers of the paseo_ms_job_number module: accounts of a job number plan whose
    status is Draft ("In use"). Done jobs and accounts of other analytic plans are left out."""
    domain.append(('plan_id', 'in', JobOrder._job_number_plan_ids()))
    domain.append(('state', '=', 'draft'))
    return domain


def _job_location(partner):
    if not partner:
        return None
    parts = [partner.city or '', partner.state_id.name if partner.state_id else '']
    return ', '.join(p for p in parts if p) or None


def _job_data(order):
    partner = order.partner_id
    return {
        'id': order.id,
        'name': order.name or None,
        'code': (order.code or None) if 'code' in order._fields else None,
        'log_company_id': order.company_id.id if order.company_id else None,
        'partner_id': partner.id if partner else None,
        'partner_name': partner.name if partner else None,
        'date': order.create_date.strftime('%Y-%m-%d %H:%M:%S') if order.create_date else None,
        'location': _job_location(partner),
    }


class MechJobListAPI(http.Controller):

    def _job_page(self, kw, search=False):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        term = _search_term(kw) if search else ''
        page, limit, offset, error = _pagination(kw)
        if error:
            return error

        partner_id = str(kw.get('partner_id') or kw.get('partnerId') or '').strip()
        if partner_id and not partner_id.isdigit():
            return _json_response(False, 400, {'message': "partner_id must be a number"})

        JobOrder = request.env['account.analytic.account'].sudo()
        domain = _draft_only(JobOrder, [('company_id', '=', employee.company_id.id)])
        if partner_id:
            domain.append(('partner_id', '=', int(partner_id)))
        if term:
            fields_ = [f for f in ('name', 'code', 'partner_id.name', 'partner_id.city')
                       if f.split('.')[0] in JobOrder._fields]
            domain += ['|'] * (len(fields_) - 1) + [(f, 'ilike', term) for f in fields_]

        total = JobOrder.search_count(domain)
        orders = JobOrder.search(domain, offset=offset, limit=limit, order='create_date desc, id desc')

        data = {
            'job_orders': [_job_data(order) for order in orders],
            'count': len(orders),
            'pagination': _page_info(page, limit, total),
        }
        if term:
            data['search'] = term
        return _json_response(True, 200, data)

    @http.route('/api/mech/jobs', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def job_list(self, **kw):
        return self._job_page(kw)

    @http.route('/api/mech/jobs/search', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def job_search(self, **kw):
        return self._job_page(kw, search=True)

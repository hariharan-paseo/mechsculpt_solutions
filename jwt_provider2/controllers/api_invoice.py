# -*- coding: utf-8 -*-
"""
Invoice series API (Bearer token from /api/http/login)

    GET /api/v1/invoice-series      list every invoice series of every organization

Odoo has no separate "series" record: customer invoice numbers come from Odoo's default
sequence of the sale journal (account.move sequence mixin), e.g. INV/26-27/00001.
Only customer invoices (move_type = 'out_invoice') are used, so documentType is always
'tax_invoice'.

One series = one sale journal x one financial year:
  * id              "<journalId>-<year>"  (stable, map by id)
  * organizationId  the journal's company
  * year            start year of the company's financial year (2026 = FY 2026-27)
  * prefix          sequence_prefix of the invoices of that year, e.g. "INV/26-27/"
  * prefixLocked    true = at least one invoice of the series exists (number assigned)

The current financial year of each company's default sales journal is always listed:
before its first invoice it shows the prefix Odoo's default sequence will use
(prefixLocked = false); the real prefix is fixed by the first posted invoice.
This is a configuration read: no current / next / last number is returned.
"""
import datetime
import logging
import re

import pytz

from odoo import http
from odoo.http import request

from ..JwtRequest import jwt_request
from .api_http import _json, _org_error_response, _require_model

_logger = logging.getLogger(__name__)

DOCUMENT_TYPE = 'tax_invoice'      # out_invoice only
MOVE_TYPE = 'out_invoice'
IST = pytz.timezone('Asia/Kolkata')


def _fy_start_year(company, date, cache):
    '''Start year of the company's financial year containing `date` (2026 = FY 2026-27).'''
    key = (company.id, date)
    if key not in cache:
        try:
            cache[key] = company.compute_fiscalyear_dates(date)['date_from'].year
        except Exception:  # fallback on the company fiscal year end
            last_month = int(company.fiscalyear_last_month or 12)
            last_day = int(company.fiscalyear_last_day or 31)
            ends_this_year = (date.month, date.day) <= (last_month, last_day)
            cache[key] = date.year - 1 if (last_month != 12 and ends_this_year) else date.year
    return cache[key]


def _default_prefix(journal, company, date):
    '''Prefix Odoo's default sequence gives the first customer invoice of this journal on `date`.'''
    try:
        move = request.env['account.move'].sudo().with_company(company).new({
            'move_type': MOVE_TYPE, 'journal_id': journal.id, 'company_id': company.id, 'date': date,
        })
        return re.sub(r'\d+$', '', move._get_starting_sequence())
    except Exception:
        _logger.warning("invoice series: no starting sequence for journal %s", journal.id, exc_info=True)
        return '%s/' % journal.code


def _collect_series():
    env = request.env
    Move = env['account.move'].sudo()
    Move.flush_model(['move_type', 'name', 'sequence_prefix', 'date', 'journal_id', 'company_id'])

    # Prefixes actually used by customer invoices, per journal and month
    env.cr.execute("""
        SELECT company_id, journal_id, sequence_prefix,
               date_trunc('month', date)::date AS month, MAX(date) AS last_date
          FROM account_move
         WHERE move_type = %s
           AND name IS NOT NULL AND name != '/'
           AND sequence_prefix IS NOT NULL AND sequence_prefix != ''
         GROUP BY company_id, journal_id, sequence_prefix, date_trunc('month', date)
    """, (MOVE_TYPE,))
    rows = env.cr.fetchall()

    companies = env['res.company'].sudo().with_context(active_test=False).browse({r[0] for r in rows})
    fy_cache, series = {}, {}
    for company_id, journal_id, prefix, month, last_date in rows:
        company = companies.filtered(lambda c: c.id == company_id)
        year = _fy_start_year(company, month, fy_cache)
        key = (journal_id, year)
        # several prefixes in one year (format changed): keep the most recently used one
        if key not in series or last_date > series[key]['_last']:
            series[key] = {'_last': last_date, 'company_id': company_id, 'prefix': prefix, 'locked': True}

    # Current financial year of each company's default sales journal (Odoo's default for out_invoice)
    today = datetime.datetime.now(IST).date()
    Journal = env['account.journal'].sudo()
    for company in env['res.company'].sudo().with_context(active_test=False).search([]):
        journal = Journal.search([('type', '=', 'sale'), ('company_id', '=', company.id)], limit=1)
        if not journal:
            continue
        year = _fy_start_year(company, today, fy_cache)
        if (journal.id, year) not in series:
            series[(journal.id, year)] = {'_last': None, 'company_id': company.id,
                                          'prefix': _default_prefix(journal, company, today), 'locked': False}

    data = [{
        'id': '%s-%s' % (journal_id, year),
        'organizationId': str(s['company_id']),
        'documentType': DOCUMENT_TYPE,
        'year': year,
        'prefix': s['prefix'],
        'prefixLocked': s['locked'],
    } for (journal_id, year), s in series.items()]
    # year descending, then documentType (then organization / prefix for a stable order)
    data.sort(key=lambda d: (-d['year'], d['documentType'], int(d['organizationId']), d['prefix']))
    return data


class InvoiceSeriesApiController(http.Controller):

    @http.route('/api/v1/invoice-series', type='http', auth='public', methods=['GET'], csrf=False, cors='*')
    @jwt_request.middlewares('jwt')
    def list_invoice_series(self, **kw):
        try:
            _require_model('account.move', 'Invoicing')
            return _json({'success': True, 'data': _collect_series()})
        except Exception as e:
            return _org_error_response(e, 'list_invoice_series')

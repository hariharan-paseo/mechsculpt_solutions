# -*- coding: utf-8 -*-
"""
MechSculpt ESS - Payslips screen (logged-in employee, Bearer token)

GET  /api/mech/payslips/summary            "Latest payslip" card + "This financial year" tiles (?fy=2026)
GET  /api/mech/payslips                    "All payslips" list, ?year=2026&page=1&limit=20 (+ years for the dropdown)
GET  /api/mech/payslips/<id>               one payslip: earnings, deductions, employer contributions
GET  /api/mech/payslips/<id>/download      the salary slip PDF (company format of paseo_ms_hrms), ?download=1
POST /api/mech/payslips/<id>/email         e-mail the salary slip PDF to the employee

Only the employee's own payslips that payroll has validated or paid are returned (same rule as
paseo_ms_hrms "employee sees only own validated payslip"). Draft and cancelled payslips and
refund (credit note) payslips are never sent to the app.

Income tax and PF on the financial-year tiles come from the payslip lines:
  * a salary rule tagged on its "Salary Slip Row" as Income Tax Retention / Employee CPF / Employer CPF
    (paseo_ms_hrms), or
  * a salary rule code listed in these system parameters (comma separated, defaults shown):
      jwt_provider2.payslip_tax_codes           TDS,INCOME_TAX,IT,ITAX
      jwt_provider2.payslip_pf_codes            PF,EPF,PFE,PF_EMP,EMP_PF,EE_PF
      jwt_provider2.payslip_pf_employer_codes   PF_ER,EPF_ER,PFR,ER_PF,EMPLOYER_PF
      jwt_provider2.payslip_pf_include_employer 0   (1 = "PF saved" also counts the employer share)
"""
import logging
from datetime import date

from dateutil.relativedelta import relativedelta

from odoo import http
from odoo.http import request

from .api_mech import _response, _body, _json_api, _pagination, _page_info
from .api_employee import _current_employee, _input, _to_bool
from .api_ess_common import (
    _employee_header, _employee_code, _local_today, _round, _short_date, _money, _format_amount,
    _currency_data, _render_pdf, _pdf_response, _employee_email, _email_rate_limited, _mask_email,
    _send_document_email, _int_param)

_logger = logging.getLogger(__name__)

VISIBLE_STATES = ('validated', 'paid', 'done')
PAYSLIP_REPORTS = ['paseo_ms_hrms.action_report_hrms_payslip', 'hr_payroll.action_report_payslip']
PARAMS = {
    'tax': ('jwt_provider2.payslip_tax_codes', 'TDS,INCOME_TAX,IT,ITAX'),
    'pf': ('jwt_provider2.payslip_pf_codes', 'PF,EPF,PFE,PF_EMP,EMP_PF,EE_PF'),
    'pf_er': ('jwt_provider2.payslip_pf_employer_codes', 'PF_ER,EPF_ER,PFR,ER_PF,EMPLOYER_PF'),
}
PF_INCLUDE_EMPLOYER_PARAM = 'jwt_provider2.payslip_pf_include_employer'
# Settings > Mobile App. On: the old direct download is closed and the list has no amounts.
CODE_REQUIRED_PARAM = 'jwt_provider2.payslip_code_required'
# paseo_ms_hrms "Salary Slip Row" tags
HRMS_ROW = {'tax': 'tax', 'cpf_ee': 'pf', 'cpf_er': 'pf_er'}


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _codes():
    ICP = request.env['ir.config_parameter'].sudo()
    return {key: {c.strip().upper() for c in (ICP.get_str(param) or default).split(',') if c.strip()}
            for key, (param, default) in PARAMS.items()}


def _pf_include_employer():
    return _to_bool(str(request.env['ir.config_parameter'].sudo().get_str(PF_INCLUDE_EMPLOYER_PARAM) or '0').strip())


def _code_required():
    return request.env['ir.config_parameter'].sudo().get_bool(CODE_REQUIRED_PARAM)


def _base_domain(employee):
    domain = [('employee_id', '=', employee.id), ('state', 'in', list(VISIBLE_STATES))]
    if 'credit_note' in request.env['hr.payslip']._fields:
        domain.append(('credit_note', '=', False))
    return domain


def _field(record, name):
    return record[name] if name in record._fields else False


def _line_category_codes(line):
    rule = line.salary_rule_id
    categories = request.env['hr.salary.rule.category']
    if rule and 'category_ids' in rule._fields:
        categories = rule.category_ids
    elif rule and 'category_id' in rule._fields:
        categories = rule.category_id
    if not categories and 'category_id' in line._fields:
        categories = line.category_id
    return set(categories.mapped('code')) | set(categories.mapped('parent_id.code'))


def _line_kind(line, codes):
    '''gross / net / tax / pf / pf_er / deduction / employer / earning / hide'''
    code = (line.code or line.salary_rule_id.code or '').upper()
    if code in ('GROSS', 'NET'):
        return code.lower()
    rule = line.salary_rule_id
    if rule and 'appears_on_payslip' in rule._fields and not rule.appears_on_payslip:
        return 'hide'
    row = _field(rule, 'hrms_slip_row') if rule else False
    if row == 'hide':
        return 'hide'
    if row in HRMS_ROW:
        return HRMS_ROW[row]
    for key in ('tax', 'pf', 'pf_er'):
        if code in codes[key]:
            return key
    categories = _line_category_codes(line)
    if 'COMP' in categories:
        return 'employer'
    if 'DED' in categories or (line.total or 0.0) < 0:
        return 'deduction'
    return 'earning'


def _amounts(slip, codes):
    '''Totals of one payslip from its lines.'''
    slip = slip.sudo()
    result = {'gross': None, 'net': None, 'tax': 0.0, 'pf': 0.0, 'pf_er': 0.0,
              'earnings': [], 'deductions': [], 'employer': []}
    for line in slip.line_ids.sorted(lambda l: (l.sequence if 'sequence' in l._fields else 0, l.id)):
        kind = _line_kind(line, codes)
        total = line.total or 0.0
        if kind in ('gross', 'net'):
            result[kind] = total
            continue
        if kind == 'hide' or not total:
            continue
        item = {'code': line.code, 'name': line.name, 'amount': abs(total)}
        if kind in ('tax', 'pf'):
            result[kind] += abs(total)
            result['deductions'].append(item)
        elif kind == 'pf_er':
            result['pf_er'] += abs(total)
            result['employer'].append(item)
        elif kind == 'deduction':
            result['deductions'].append(item)
        elif kind == 'employer':
            result['employer'].append(item)
        else:
            result['earnings'].append(item)
    if result['net'] is None:
        result['net'] = _field(slip, 'net_wage') or 0.0
    if result['gross'] is None:
        result['gross'] = _field(slip, 'gross_wage') or sum(i['amount'] for i in result['earnings'])
    return result


def _credited_on(slip):
    '''Payment date of the payslip, else the PAY DAY printed on the company salary slip.'''
    slip = slip.sudo()
    paid = _field(slip, 'paid_date')
    if paid:
        return paid
    if hasattr(slip, '_hrms_pay_day'):
        try:
            return slip._hrms_pay_day()
        except Exception:
            _logger.debug("pay day not available for payslip %s", slip.id, exc_info=True)
    return slip.date_to


def _slip_data(slip, today, codes, detail=False):
    slip = slip.sudo()
    currency = slip.company_id.currency_id
    amounts = _amounts(slip, codes)
    credited = _credited_on(slip)
    period = slip.date_to or slip.date_from
    data = {
        'id': slip.id,
        'reference': _field(slip, 'number') or slip.name,
        'name': slip.name,
        'month': period.month if period else None,
        'year': period.year if period else None,
        'monthLabel': period.strftime('%B') if period else None,            # "October"
        'periodLabel': period.strftime('%b %Y') if period else None,        # "Oct 2026"
        'dateFrom': slip.date_from.isoformat() if slip.date_from else None,
        'dateTo': slip.date_to.isoformat() if slip.date_to else None,
        'creditedOn': credited.isoformat() if credited else None,
        'creditedDisplay': ("Credited %s" % _short_date(credited, today)) if credited else None,
        'netPay': _money(amounts['net'], currency),
        'grossPay': _money(amounts['gross'], currency),
        'state': slip.state,
        'status': 'paid' if slip.state == 'paid' else 'validated',
        'emailUrl': '/api/mech/payslips/%d/email' % slip.id,
    }
    if not _code_required():       # app versions without download codes
        data['downloadUrl'] = '/api/mech/payslips/%d/download' % slip.id
    if detail:
        total_ded = sum(i['amount'] for i in amounts['deductions'])
        fmt = lambda items: [dict(i, amountDisplay=_format_amount(i['amount'], currency), amount=_round(i['amount']))
                             for i in items]
        days_worked = None
        if hasattr(slip, '_hrms_days_worked'):
            try:
                days_worked = _round(slip._hrms_days_worked())
            except Exception:
                days_worked = None
        data.update({
            'currency': _currency_data(currency),
            'earnings': fmt(amounts['earnings']),
            'deductions': fmt(amounts['deductions']),
            'employerContributions': fmt(amounts['employer']),
            'totalDeductions': _money(total_ded, currency),
            'incomeTax': _money(amounts['tax'], currency),
            'pfEmployee': _money(amounts['pf'], currency),
            'pfEmployer': _money(amounts['pf_er'], currency),
            'daysWorked': days_worked,
            'payslipName': slip.name,
            'structure': slip.struct_id.name if 'struct_id' in slip._fields and slip.struct_id else None,
            'company': {'id': slip.company_id.id, 'name': slip.company_id.name},
        })
    return data


def _list_item(slip, today, codes):
    data = _slip_data(slip, today, codes)
    if _code_required():
        data.pop('netPay', None)
        data.pop('grossPay', None)
    return data


def _fy_start_month(company):
    '''First month of the financial year: the accounting setting when there is one, else
    April for India and January elsewhere.'''
    last_month = _field(company, 'fiscalyear_last_month')
    if last_month:
        return int(last_month) % 12 + 1
    return 4 if company.country_id.code == 'IN' else 1


def _financial_year(company, today, start_year=None):
    start_month = _fy_start_month(company)
    if start_year is None:
        start_year = today.year if today.month >= start_month else today.year - 1
    first = date(start_year, start_month, 1)
    last = first + relativedelta(years=1, days=-1)
    label = ('FY %d–%s' % (first.year, str(last.year)[-2:])) if start_month != 1 else 'FY %d' % first.year
    return first, last, label


def _fy_summary(employee, today, codes, start_year=None):
    company = employee.company_id.sudo()
    currency = company.currency_id
    first, last, label = _financial_year(company, today, start_year)
    slips = request.env['hr.payslip'].sudo().search(
        _base_domain(employee) + [('date_to', '>=', first), ('date_to', '<=', last)])
    net = tax = pf = pf_er = gross = 0.0
    for slip in slips:
        amounts = _amounts(slip, codes)
        net += amounts['net'] or 0.0
        gross += amounts['gross'] or 0.0
        tax += amounts['tax']
        pf += amounts['pf']
        pf_er += amounts['pf_er']
    pf_saved = pf + (pf_er if _pf_include_employer() else 0.0)
    return {
        'label': label,
        'title': "This financial year · %s" % label,
        'dateFrom': first.isoformat(),
        'dateTo': last.isoformat(),
        'startYear': first.year,
        'payslipCount': len(slips),
        'netPaid': _money(net, currency),
        'grossPaid': _money(gross, currency),
        'incomeTax': _money(tax, currency),
        'pfSaved': _money(pf_saved, currency),
        'pfEmployee': _money(pf, currency),
        'pfEmployer': _money(pf_er, currency),
    }


def _years(employee):
    slips = request.env['hr.payslip'].sudo().search(_base_domain(employee))
    return sorted({s.date_to.year for s in slips if s.date_to}, reverse=True)


def _find_slip(employee, slip_id):
    slip = request.env['hr.payslip'].sudo().search(_base_domain(employee) + [('id', '=', slip_id)], limit=1)
    if not slip:
        return None, _response(False, 404, {'message': "Payslip not found"})
    return slip, None


def _slip_pdf(slip):
    pdf, _report = _render_pdf(PAYSLIP_REPORTS, slip.ids)
    return pdf


def _slip_filename(slip, employee):
    period = slip.date_to or slip.date_from
    return 'Payslip-%s-%s' % (period.strftime('%b-%Y') if period else slip.id,
                              _employee_code(employee) or employee.name)


# ---------------------------------------------------------------------------
# controller
# ---------------------------------------------------------------------------
class MechPayslipController(http.Controller):

    @http.route('/api/mech/payslips/summary', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def payslip_summary(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        fy, error = _int_param(kw, 'fy')
        if error:
            return error
        today = _local_today(employee)
        codes = _codes()
        latest = request.env['hr.payslip'].sudo().search(
            _base_domain(employee), order='date_to desc, id desc', limit=1)
        latest_data = None
        if latest:
            latest_data = _slip_data(latest, today, codes)
            credited = _credited_on(latest)
            latest_data['caption'] = ' · '.join(p for p in (
                "Net pay", ("credited %s" % _short_date(credited, today)) if credited else None,
                "emailed to you on payday") if p)
        currency = employee.company_id.currency_id
        return _response(True, 200, {
            'message': "Payslip summary fetched successfully",
            'employee': _employee_header(employee),
            'currency': _currency_data(currency),
            'latest': latest_data,
            'financialYear': _fy_summary(employee, today, codes, fy),
            'years': _years(employee),
        })

    @http.route('/api/mech/payslips', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def payslip_list(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        page, limit, offset, error = _pagination(kw)
        if error:
            return error
        today = _local_today(employee)
        years = _years(employee)
        raw_year = str(kw.get('year') or '').strip().lower()
        if raw_year in ('', 'latest'):
            year = years[0] if years else today.year
        elif raw_year == 'all':
            year = None
        elif raw_year.isdigit() and 2000 <= int(raw_year) <= today.year + 1:
            year = int(raw_year)
        else:
            return _response(False, 400, {'message': "year must be a 4 digit year or all"})

        domain = _base_domain(employee)
        if year:
            domain += [('date_to', '>=', date(year, 1, 1)), ('date_to', '<=', date(year, 12, 31))]
        Payslip = request.env['hr.payslip'].sudo()
        total = Payslip.search_count(domain)
        slips = Payslip.search(domain, offset=offset, limit=limit, order='date_to desc, id desc')
        codes = _codes()
        return _response(True, 200, {
            'payslips': [_list_item(s, today, codes) for s in slips],
            'count': len(slips),
            'pagination': _page_info(page, limit, total),
            'year': year,
            'years': years,
            'currency': _currency_data(employee.company_id.currency_id),
        })

    @http.route('/api/mech/payslips/<int:slip_id>', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def payslip_detail(self, slip_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        slip, error = _find_slip(employee, slip_id)
        if error:
            return error
        return _response(True, 200, {
            'message': "Payslip fetched successfully",
            'employee': _employee_header(employee),
            'payslip': _slip_data(slip, _local_today(employee), _codes(), detail=True),
        })

    @http.route('/api/mech/payslips/<int:slip_id>/download', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def payslip_download(self, slip_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        if _code_required():
            return _response(False, 403, {'message': "Please update the app to download your payslip"})
        slip, error = _find_slip(employee, slip_id)
        if error:
            return error
        pdf = _slip_pdf(slip)
        if not pdf:
            return _response(False, 503, {'message': "The salary slip is not available. Please contact HR"})
        _logger.info("Payslip %s downloaded from app by %s (id %s)", slip.id, employee.name, employee.id)
        return _pdf_response(pdf, _slip_filename(slip, employee), download=_to_bool(kw.get('download')))

    @http.route('/api/mech/payslips/<int:slip_id>/email', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def payslip_email(self, slip_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        slip, error = _find_slip(employee, slip_id)
        if error:
            return error
        body = _body()
        email, error = _employee_email(employee, _input(body, kw, 'send_to', 'sendTo'))
        if error:
            return error
        error = _email_rate_limited(employee)
        if error:
            return error
        pdf = _slip_pdf(slip)
        if not pdf:
            return _response(False, 503, {'message': "The salary slip is not available. Please contact HR"})
        period = slip.date_to or slip.date_from
        month = period.strftime('%B %Y') if period else slip.name
        _send_document_email(employee, email, "Payslip for %s - %s" % (month, employee.name),
                             "Please find attached your payslip for %s." % month,
                             [(_slip_filename(slip, employee) + '.pdf', pdf)], 'hr.payslip', slip.id)
        return _response(True, 200, {
            'message': "Your payslip for %s has been sent to %s" % (month, _mask_email(email)),
            'sentTo': _mask_email(email),
            'payslipId': slip.id,
        })

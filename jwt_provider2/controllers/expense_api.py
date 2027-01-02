"""
MechSculpt ESS - Expenses (Bearer token since 20.0.1.8.0)

Same authentication and response as the other mobile APIs:
    header  Authorization: Bearer <accessToken>     (from POST /api/mech/employee/login)
    answer  {"success": true, "statusCode": 200, "data": {...}} with the HTTP status = statusCode

GET|POST /api/mech/expenses               ?year=2026&month=12  or  ?date_from=&date_to=, &limit=&offset=
GET|POST /api/mech/expense/categories
POST     /api/mech/expense/create         {"category_id": 12, "amount": 450, "date": "2026-12-09",
                                           "description": "Taxi to site", "job_id": "JOB-0042",
                                           "receipt_name": "taxi.jpg", "receipt_data": "<base64>",
                                           "submit": true}
         new in 20.0.1.24.0: company_id, purchase_person_id, vendor_id, invoice_number, allow_duplicate_invoice
GET      /api/mech/expenses/<id>                       one claim
POST     /api/mech/expenses/<id>/update                change a pending claim (only the changed fields)
POST     /api/mech/expenses/<id>/resubmit              change a refused claim and send it again
POST     /api/mech/expenses/<id>/withdraw              remove a pending claim

Parameters go in the JSON body (POST) or the query string (GET). A body still wrapped as
JSON-RPC ({"jsonrpc": "2.0", "params": {...}}) is read too.
Changed: these routes used to be JSON-RPC with emp_pin + log_company_id in the body and no
token. emp_pin / log_company_id are no longer accepted: the employee comes from the token.
"""
import base64
import binascii
import calendar
import logging
import mimetypes
import re
from datetime import date, datetime

from odoo import Command, fields, http
from odoo.exceptions import UserError, ValidationError
from odoo.http import request

from .api_ess_common import EXPENSE_GST_VALUES, _gst_status
from .api_mech import _response, _body, _json_api
from .api_employee import _current_employee, _iso, _to_bool
from ..models.hr_expense import invoice_key

_logger = logging.getLogger(__name__)

MAX_RECEIPT_BYTES = 5 * 1024 * 1024          # 5 MB, as shown in the app
RECEIPT_EXTENSIONS = ('pdf', 'jpg', 'jpeg', 'png')
ISO_DATE = re.compile(r'\d{4}-\d{2}-\d{2}')


def _fmt_date(value):
    return value.strftime('%Y-%m-%d') if value else None


def _money(value):
    return round(value or 0.0, 2)


def _parse_date(value):
    """Strict YYYY-MM-DD (as in the API document). Returns False when not valid.

    Loose forms like 01/11/2026, 28-11-2026 or 2026-1-5 are rejected: a day-first
    date such as 01/11 is ambiguous and must not be guessed."""
    if not value:
        return False
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    value = str(value).strip()
    if not ISO_DATE.fullmatch(value):
        return False
    try:
        return datetime.strptime(value, '%Y-%m-%d').date()   # also rejects 2026-02-30
    except ValueError:
        return False


def _status(state):
    """Odoo expense state -> status shown in the app."""
    if state == 'refused':
        return 'refused'
    if state in ('done', 'paid'):
        return 'paid'
    if state in ('approved', 'posted', 'in_payment'):
        return 'approved'
    return 'pending'          # draft, reported, submitted


def _params(kw):
    """Query string + JSON body (a JSON-RPC "params" wrapper is unwrapped)."""
    body = _body()
    if isinstance(body.get('params'), dict):
        body = body['params']
    return {**kw, **body}


def _get_employee(kw):
    """Employee of the Bearer token (same check as the other mobile APIs).
    :return: (employee, None) or (None, error response)"""
    record, employee, error = _current_employee(kw)
    if error:
        return None, error
    return employee.sudo(), None


PENDING_STATES = ('draft', 'submitted')
INVOICE_MAX = 64


def _person(employee, with_code=False):
    if not employee:
        return None
    data = {'id': employee.id, 'name': employee.name}
    if with_code:
        data['code'] = _person_code(employee)
    return data


def _person_code(employee):
    '''Employee number shown in the app. The badge id is left out: it can be used to sign in.'''
    emp = employee.sudo()
    for name in ('hrms_employee_no', 'registration_number'):
        if name in emp._fields and emp[name]:
            return emp[name]
    return None


def _decision(exp):
    status = _status(exp.state)
    if status == 'pending':
        return None
    by = exp.mobile_decided_by_id
    if not by and status != 'refused':      # decided before this version
        by = exp.manager_id
    on = exp.mobile_decided_on
    if not on and status != 'refused' and 'approval_date' in exp._fields:
        on = exp.approval_date
    return {
        'by_name': by.name or None,
        'on': _iso(on) if on else None,
        'reason': exp.mobile_decision_reason or None,
    }


def _claim_info(exp):
    exp = exp.sudo()
    job = exp.job_id
    company = exp.company_id
    vendor = exp.vendor_id
    receipts = request.env['ir.attachment'].sudo().search(
        [('res_model', '=', 'hr.expense'), ('res_id', '=', exp.id), ('res_field', '=', False)], order='id')
    return {
        'id': exp.id,
        'name': exp.name,
        'category_id': exp.product_id.id if exp.product_id else None,
        'category': exp.product_id.name if exp.product_id else None,
        'amount': _money(exp.total_amount_currency),
        'currency': exp.currency_id.name if exp.currency_id else None,
        'currency_symbol': exp.currency_id.symbol if exp.currency_id else None,
        'date': _fmt_date(exp.date),
        'status': _status(exp.state),
        'state': exp.state,
        'job_id': job.id if job else None,
        'job_name': job.name if job else None,
        'job_partner_name': job.partner_id.name if job and job.partner_id else None,
        'claim_number': exp.mobile_claim_number or None,
        'gst_status': _gst_status(exp.gst_status),
        'payment_mode': exp.payment_mode,
        'paid_by': dict(PAYMENT_MODES).get(exp.payment_mode),
        'payment_method': _payment_method_data(exp.payment_method_line_id)
        if exp.payment_mode == 'company_account' and exp.payment_method_line_id else None,
        'company': {'id': company.id, 'name': company.name,
                    'currency': {'code': company.currency_id.name, 'symbol': company.currency_id.symbol}},
        'purchase_person': _person(exp.mobile_purchase_person_id or exp.employee_id, with_code=True),
        'vendor': {'id': vendor.id, 'name': vendor.name, 'city': vendor.city or None,
                   'gst_status': vendor.gst_status or None,
                   'phone': vendor.phone or None} if vendor else None,
        'invoice_number': exp.mobile_invoice_number or None,
        'submitted_by': _person(exp.mobile_submitted_by_id or exp.employee_id),
        'receipts': [{'id': a.id, 'name': a.name, 'size': a.file_size} for a in receipts],
        'decision': _decision(exp),
    }


def _to_id(value):
    '''Positive database id sent as a number or digits, else None.'''
    if isinstance(value, bool):
        return None
    text = str(value).strip()
    return int(text) if text.isdigit() and 0 < int(text) <= 2147483647 else None


def _claim_company(value):
    company_id = _to_id(value)
    company = request.env['res.company'].sudo().browse(company_id or []).exists()
    return company if company and company.active else None


def _company_domain(company):
    return ['|', ('company_id', '=', False), ('company_id', '=', company.id)]


def _find_category(company, category_id):
    return request.env['product.product'].sudo().with_company(company).search(
        [('id', '=', category_id), ('can_be_expensed', '=', True)] + _company_domain(company), limit=1)


def _find_job(company, job_ref):
    '''Job order by numeric id or name (as in 5.9).'''
    Job = request.env['account.analytic.account'].sudo()
    domain = _company_domain(company)
    if isinstance(job_ref, int) and not isinstance(job_ref, bool):
        return Job.search([('id', '=', job_ref)] + domain, limit=1)
    text = str(job_ref).strip()
    if text.isdigit():
        return Job.search(['|', ('id', '=', int(text)), ('name', '=', text)] + domain, limit=1)
    return Job.search([('name', '=', text)] + domain, limit=1)


def _find_person(employee, company, value):
    person_id = _to_id(value)
    return request.env['hr.employee'].sudo().search(
        [('id', '=', person_id or 0), ('company_id', 'in', [employee.company_id.id, company.id])], limit=1)


PAYMENT_MODES = (('own_account', "Employee"), ('company_account', "Company"))


def _payment_methods(company):
    '''Payment methods of company-paid expenses, the same list as the Odoo expense form.'''
    expense = request.env['hr.expense'].sudo().with_company(company).new({'company_id': company.id})
    return expense.selectable_payment_method_line_ids._origin


def _payment_method_data(line):
    return {'id': line.id, 'name': line.name,
            'journal_id': line.journal_id.id, 'journal_name': line.journal_id.name}


def _find_vendor(company, value):
    return request.env['res.partner'].sudo().search(
        [('id', '=', _to_id(value) or 0), ('supplier_rank', '>', 0)] + _company_domain(company), limit=1)


def _expense_values(kw, employee, expense=None):
    '''
    Check the request and build the values of a claim.
    expense=None: create (missing fields get their default).
    Else update: only the fields that were sent; null clears, a missing field stays.

    Returns (values, company, None) or (None, None, error_response).
    '''
    creating = expense is None
    vals = {}
    fail = lambda status, message: (None, None, _response(False, status, {'message': message}))
    sent = lambda name: creating or name in kw

    # ---- company of the claim: category, vendor and job must belong to it
    company = employee.company_id if creating else expense.company_id
    changed_company = False
    if kw.get('company_id') not in (None, ''):
        company = _claim_company(kw.get('company_id'))
        if not company:
            return fail(404, 'Company not found')
        changed_company = not creating and company != expense.company_id
    elif not creating and 'company_id' in kw:
        return fail(400, 'company_id cannot be empty')
    if creating or changed_company:
        vals.update(company_id=company.id, currency_id=company.currency_id.id,
                    mobile_claim_company=company != employee.company_id)
    if changed_company:
        vals['employee_id'] = employee.id      # Odoo clears the employee on a company change

    # ---- category (expense product)
    product = expense.product_id if not creating else None
    if sent('category_id'):
        category_id = _to_id(kw.get('category_id') or 0)
        if not category_id:
            return fail(400, 'category_id is required')
        product = _find_category(company, category_id)
        if not product:
            return fail(404, 'Category not found')
        vals['product_id'] = product.id
    elif changed_company and product and not _find_category(company, product.id):
        return fail(404, 'Category not found')

    # ---- amount
    if sent('amount'):
        try:
            amount = float(kw.get('amount'))
        except (TypeError, ValueError):
            amount = 0.0
        if not 0 < amount < 1e9:
            return fail(400, 'amount must be a number greater than 0')
        vals['total_amount_currency'] = amount
    elif changed_company:
        vals['total_amount_currency'] = expense.total_amount_currency

    # ---- paid by (default: the employee) and, when the company pays, the payment method
    mode = expense.payment_mode if not creating else 'own_account'
    if 'payment_mode' in kw and kw.get('payment_mode') not in (None, ''):
        mode = str(kw.get('payment_mode')).strip()
        if mode not in dict(PAYMENT_MODES):
            return fail(400, 'payment_mode must be own_account or company_account')
        vals['payment_mode'] = mode
    elif creating:
        vals['payment_mode'] = mode
    if mode == 'company_account':
        method_ref = kw.get('payment_method_line_id')
        methods = _payment_methods(company)
        if method_ref not in (None, ''):
            method = methods.filtered(lambda line: line.id == _to_id(method_ref))
            if not method:
                return fail(404, 'Payment method not found')
            vals['payment_method_line_id'] = method.id
        elif not methods:
            return fail(400, 'No payment method is set up for company-paid expenses. Please contact Accounts')
        elif creating or changed_company or expense.payment_mode != mode:
            vals['payment_method_line_id'] = methods[0].id

    # ---- date (default today)
    if sent('date'):
        if kw.get('date'):
            exp_date = _parse_date(kw.get('date'))
            if not exp_date:
                return fail(400, 'date must be YYYY-MM-DD')
        elif creating:
            exp_date = fields.Date.today()
        else:
            return fail(400, 'date cannot be empty')
        vals['date'] = exp_date

    if sent('description'):
        vals['name'] = str(kw.get('description') or '').strip() or product.name

    # ---- job order
    if sent('job_id'):
        job_ref = kw.get('job_id')
        job = False
        if job_ref not in (None, '', False):
            job = _find_job(company, job_ref)
            if not job:
                return fail(404, 'Job order not found')
        vals['job_id'] = job.id if job else False
    elif changed_company and expense.job_id.company_id and expense.job_id.company_id != company:
        return fail(404, 'Job order not found')

    # ---- purchase person (default: the employee of the token)
    if sent('purchase_person_id'):
        person = employee
        if kw.get('purchase_person_id') not in (None, ''):
            person = _find_person(employee, company, kw.get('purchase_person_id'))
            if not person:
                return fail(404, 'Purchase person not found')
        vals['mobile_purchase_person_id'] = person.id

    # ---- GST / non GST (20.0.1.32.0): optional; when set, the vendor must be of the same kind
    gst_status = None          # only what the app sends now; a stored value never blocks an app without it
    if kw.get('gst_status') not in (None, ''):
        gst_status = _gst_status(kw.get('gst_status'))
        if not gst_status:
            return fail(400, 'gst_status must be GST or NONGST')
        vals['gst_status'] = EXPENSE_GST_VALUES[gst_status]

    # ---- vendor and invoice number
    if sent('vendor_id'):
        vendor = False
        if kw.get('vendor_id') not in (None, ''):
            vendor = _find_vendor(company, kw.get('vendor_id'))
            if not vendor:
                return fail(404, 'Vendor not found')
        vals['vendor_id'] = vendor.id if vendor else False
    elif changed_company and expense.vendor_id.company_id and expense.vendor_id.company_id != company:
        return fail(404, 'Vendor not found')
    chosen = vals['vendor_id'] if 'vendor_id' in vals else (expense.vendor_id.id if not creating else False)
    vendor = request.env['res.partner'].sudo().browse(chosen or [])
    if gst_status:
        if vendor and vendor.gst_status != gst_status:
            return fail(400, '%s is not a %s vendor' % (vendor.name, gst_status))
    elif 'vendor_id' in vals and vendor.gst_status:
        vals['gst_status'] = EXPENSE_GST_VALUES[vendor.gst_status]      # follow the vendor
    if sent('invoice_number'):
        number = str(kw.get('invoice_number') or '').strip()
        if len(number) > INVOICE_MAX:
            return fail(400, 'invoice_number can be at most %d characters' % INVOICE_MAX)
        vals['mobile_invoice_number'] = number or False

    return vals, company, None


def _duplicate_invoice(vals):
    '''409 when the same vendor and invoice number are already on a claim that was not refused.'''
    vendor_id, number = vals.get('vendor_id'), vals.get('mobile_invoice_number')
    if not vendor_id or not invoice_key(number):
        return None
    clash = request.env['hr.expense'].sudo().search_count([
        ('vendor_id', '=', vendor_id), ('mobile_invoice_key', '=', invoice_key(number)),
        ('state', '!=', 'refused')], limit=1)
    if not clash:
        return None
    vendor = request.env['res.partner'].sudo().browse(vendor_id)
    return _response(False, 409, {'message': 'Invoice %s from %s was already claimed' % (number, vendor.name),
                                  'code': 'duplicate_invoice'})


def _find_claim(employee, expense_id):
    expense = request.env['hr.expense'].sudo().search(
        [('id', '=', expense_id), ('employee_id', '=', employee.id)], limit=1)
    if not expense:
        return None, _response(False, 404, {'message': 'Claim not found'})
    # nobody can decide the claim between the status check and the change
    request.env.cr.execute('SELECT id FROM hr_expense WHERE id = %s FOR NO KEY UPDATE', [expense.id])
    return expense.with_company(expense.company_id), None


def _save_changes(kw, employee, expense):
    '''Apply the changed fields and the receipt. Returns an error response or None.'''
    vals, company, error = _expense_values(kw, employee, expense)
    if error:
        return error
    receipt_vals, error = _read_receipt(kw)
    if error:
        return error
    if vals:
        expense.with_company(company).write(vals)
    if receipt_vals or _to_bool(kw.get('remove_receipt')):
        Attachment = request.env['ir.attachment'].sudo()
        Attachment.search([('res_model', '=', 'hr.expense'), ('res_id', '=', expense.id),
                           ('res_field', '=', False)]).unlink()
        if receipt_vals:
            Attachment.create(dict(receipt_vals, res_model='hr.expense', res_id=expense.id))
    return None


def _read_receipt(kw):
    """Read the optional receipt from the request.
    :return: (attachment vals or None, error response or None)"""
    data = kw.get('receipt_data')
    if not data:
        return None, None

    name = (kw.get('receipt_name') or '').strip()
    ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
    if ext not in RECEIPT_EXTENSIONS:
        return None, _response(False, 400, {
            'message': 'receipt_name must end with .pdf, .jpg, .jpeg or .png'
        })

    data = str(data).strip()
    if data.startswith('data:') and ',' in data:      # data URL prefix from the app
        data = data.split(',', 1)[1]
    data = ''.join(data.split())

    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return None, _response(False, 400, {
            'message': 'receipt_data is not valid base64'
        })

    if not raw:
        return None, _response(False, 400, {'message': 'Receipt file is empty'})
    if len(raw) > MAX_RECEIPT_BYTES:
        return None, _response(False, 400, {
            'message': 'Receipt is larger than 5 MB'
        })

    return {
        'name': name,
        # raw bytes: on Odoo 20, 'datas' with an image type fails in ir.attachment create
        'raw': raw,
        'mimetype': mimetypes.guess_type(name)[0] or 'application/octet-stream',
    }, None


def _submit_expense(expense):
    """Best effort: send the expense for approval.
    Handles both flows: a separate expense report model (hr.expense.sheet) or
    submitting the expense itself. Never raises: the expense stays saved.
    :return: True when submitted"""
    try:
        with request.env.cr.savepoint():
            exp = expense          # stays on the API user, not the employee's own user
            if 'hr.expense.sheet' in request.env:
                sheet = request.env['hr.expense.sheet'].with_env(exp.env).create({
                    'name': expense.name,
                    'employee_id': expense.employee_id.id,
                    'company_id': expense.company_id.id,
                    'expense_line_ids': [Command.set(expense.ids)],
                })
                sheet.action_submit_sheet()
            elif hasattr(exp, 'action_submit'):
                exp.action_submit()
            else:
                return False
        return True
    except Exception:
        _logger.exception('Mobile expense %s saved but not submitted', expense.id)
        return False


def _expense_approver(employee):
    """Expense approver shown on the Expenses overview (7 Dec 2026 audit):
    {"id", "name", "team"} where team is the approver's department (e.g. "Accounts").
    The approver is the employee's Expense approver (Employee > Work Information)."""
    emp = employee.sudo()
    user = emp.expense_manager_id if 'expense_manager_id' in emp._fields else False
    if not user:
        return None
    approver_emp = user.employee_ids.filtered(lambda e: e.company_id == emp.company_id)[:1] \
        or user.employee_ids[:1]
    return {
        'id': user.id,
        'name': user.name,
        'team': approver_emp.department_id.name or None,
        'role': "Expense approver",
    }


def _period_label(date_from, date_to):
    today = fields.Date.today()
    if date_from == today.replace(day=1) and date_to and date_to.month == today.month \
            and date_to.year == today.year:
        return 'This month'
    if date_from and date_to and date_from.day == 1 and date_from.month == date_to.month \
            and date_from.year == date_to.year:
        return date_from.strftime('%B %Y')
    return '%s – %s' % (date_from.strftime('%d %b %Y'), date_to.strftime('%d %b %Y'))


class MechExpenseAPI(http.Controller):

    # ================= LIST =================
    @http.route(
        '/api/mech/expenses',
        type='http',
        auth='public',
        methods=['GET', 'POST'],
        csrf=False,
        cors='*',
        save_session=False,
    )
    @_json_api
    def get_expenses(self, **kw):
        kw = _params(kw)
        employee, error = _get_employee(kw)
        if error:
            return error

        try:
            limit = int(kw.get('limit') or 80)
            offset = int(kw.get('offset') or 0)
            year = int(kw.get('year') or 0)
            month = int(kw.get('month') or 0)
        except (TypeError, ValueError):
            return _response(False, 400, {
                'message': 'limit, offset, year and month must be numbers'
            })
        limit = max(1, min(limit, 500))
        offset = max(0, offset)

        # ---- period: date_from / date_to, or a month (default: this month)
        if kw.get('date_from') or kw.get('date_to'):
            if not (kw.get('date_from') and kw.get('date_to')):
                return _response(False, 400, {
                    'message': 'Send both date_from and date_to'
                })
            date_from = _parse_date(kw.get('date_from'))
            date_to = _parse_date(kw.get('date_to'))
            if not date_from or not date_to:
                return _response(False, 400, {
                    'message': 'date_from and date_to must be YYYY-MM-DD'
                })
            if date_from and date_to and date_from > date_to:
                return _response(False, 400, {
                    'message': 'date_from must not be after date_to'
                })
        else:
            today = fields.Date.today()
            year = year or today.year
            month = month or today.month
            if not 1 <= month <= 12 or not 2000 <= year <= 2100:
                return _response(False, 400, {
                    'message': 'month must be 1 to 12 and year a 4 digit year'
                })
            date_from = date(year, month, 1)
            date_to = date(year, month, calendar.monthrange(year, month)[1])

        domain = [('employee_id', '=', employee.id)]     # claims for any company
        if date_from:
            domain.append(('date', '>=', date_from))
        if date_to:
            domain.append(('date', '<=', date_to))

        expenses = request.env['hr.expense'].sudo().search(
            domain, order='date desc, id desc'
        )

        # Summary always covers the whole period, not just this page
        totals = {'pending': 0.0, 'approved': 0.0, 'paid': 0.0, 'refused': 0.0}
        currency = employee.company_id.currency_id
        for exp in expenses:
            amount = exp.total_amount or 0.0          # in the currency of the claim's company
            if exp.company_currency_id and exp.company_currency_id != currency:
                amount = exp.company_currency_id._convert(
                    amount, currency, employee.company_id, exp.date or fields.Date.today())
            totals[_status(exp.state)] += amount

        return _response(True, 200, {
            'employee': {
                'id': employee.id,
                'name': employee.name,
                'code': getattr(employee, 'registration_number', None) or None,
            },
            'period': {
                'year': date_from.year if date_from else None,
                'month': date_from.month if date_from else None,
                'date_from': _fmt_date(date_from),
                'date_to': _fmt_date(date_to),
                'label': _period_label(date_from, date_to),       # "This month"
            },
            # 7 Dec 2026 audit: total, count, pending, approved, paid + approver {name, team}
            'approver': _expense_approver(employee),
            'summary': {
                'claimed_total': _money(sum(totals.values())),
                'claim_count': len(expenses),
                'pending_amount': _money(totals['pending']),
                'approved_amount': _money(totals['approved']),
                'paid_amount': _money(totals['paid']),
                'refused_amount': _money(totals['refused']),
                'currency': currency.name,
                'currency_symbol': currency.symbol,
                # same figures under the names of the 7 Dec 2026 list
                'total': _money(sum(totals.values())),
                'count': len(expenses),
                'pending': _money(totals['pending']),
                'approved': _money(totals['approved']),
                'paid': _money(totals['paid']),
            },
            'expenses': [_claim_info(e) for e in expenses[offset:offset + limit]],
            'count': len(expenses[offset:offset + limit]),
        })

    # ================= CATEGORIES =================
    @http.route(
        '/api/mech/expense/categories',
        type='http',
        auth='public',
        methods=['GET', 'POST'],
        csrf=False,
        cors='*',
        save_session=False,
    )
    @_json_api
    def get_expense_categories(self, **kw):
        kw = _params(kw)
        employee, error = _get_employee(kw)
        if error:
            return error

        company = employee.company_id
        if kw.get('company_id') not in (None, ''):
            company = _claim_company(kw.get('company_id'))
            if not company:
                return _response(False, 404, {'message': 'Company not found'})
        products = request.env['product.product'].sudo().with_company(company).search(
            [('can_be_expensed', '=', True)] + _company_domain(company), order='name')

        return _response(True, 200, {
            'categories': [
                {'id': p.id, 'name': p.name} for p in products
            ],
            'count': len(products),
        })

    # ================= PAID BY / PAYMENT METHODS =================
    @http.route('/api/mech/expense/payment-methods', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def get_payment_methods(self, **kw):
        employee, error = _get_employee(kw)
        if error:
            return error
        company = employee.company_id
        if kw.get('company_id') not in (None, ''):
            company = _claim_company(kw.get('company_id'))
            if not company:
                return _response(False, 404, {'message': 'Company not found'})
        methods = [_payment_method_data(line) for line in _payment_methods(company)]
        return _response(True, 200, {
            'paid_by': [{
                'value': value,
                'label': label,
                'payment_methods': methods if value == 'company_account' else [],
            } for value, label in PAYMENT_MODES if value == 'own_account' or methods],
            'default': 'own_account',
        })

    # ================= CREATE =================
    @http.route(
        '/api/mech/expense/create',
        type='http',
        auth='public',
        methods=['POST'],
        csrf=False,
        cors='*',
        save_session=False,
    )
    @_json_api
    def create_expense(self, **kw):
        kw = _params(kw)
        employee, error = _get_employee(kw)
        if error:
            return error

        vals, company, error = _expense_values(kw, employee)
        if error:
            return error
        receipt_vals, error = _read_receipt(kw)
        if error:
            return error
        if not _to_bool(kw.get('allow_duplicate_invoice')):
            error = _duplicate_invoice(vals)
            if error:
                return error
        vals.update(employee_id=employee.id, mobile_submitted_by_id=employee.id)

        Expense = request.env['hr.expense'].sudo().with_company(company)
        try:
            with request.env.cr.savepoint():
                expense = Expense.create(vals)
                if receipt_vals:
                    receipt_vals.update({
                        'res_model': 'hr.expense',
                        'res_id': expense.id,
                    })
                    request.env['ir.attachment'].sudo().create(receipt_vals)
        except (UserError, ValidationError) as exc:
            return _response(False, 400, {'message': str(exc)})

        submit = kw.get('submit')
        if isinstance(submit, str):
            submit = submit.strip().lower() not in ('0', 'false', 'no', '')
        submit = True if submit is None else bool(submit)
        submitted = _submit_expense(expense) if submit else False

        if submitted:
            message = 'Claim submitted'
        elif submit:
            message = 'Claim saved, but it could not be submitted for approval'
        else:
            message = 'Claim saved'

        return _response(True, 200, {
            'message': message,
            'submitted': submitted,
            'has_receipt': bool(receipt_vals),
            'expense': _claim_info(expense),
        })

    # ================= ONE CLAIM =================
    @http.route('/api/mech/expenses/<int:expense_id>', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def get_expense(self, expense_id, **kw):
        employee, error = _get_employee(kw)
        if error:
            return error
        expense = request.env['hr.expense'].sudo().search(
            [('id', '=', expense_id), ('employee_id', '=', employee.id)], limit=1)
        if not expense:
            return _response(False, 404, {'message': 'Claim not found'})
        return _response(True, 200, {'expense': _claim_info(expense)})

    @http.route('/api/mech/expenses/<int:expense_id>/update', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def update_expense(self, expense_id, **kw):
        kw = _params(kw)
        employee, error = _get_employee(kw)
        if error:
            return error
        expense, error = _find_claim(employee, expense_id)
        if error:
            return error
        if expense.state not in PENDING_STATES:
            return _response(False, 409, {'message': 'This claim was already decided and cannot be changed'})
        try:
            with request.env.cr.savepoint():
                error = _save_changes(kw, employee, expense)
        except (UserError, ValidationError) as exc:
            return _response(False, 400, {'message': str(exc)})
        return error or _response(True, 200, {'expense': _claim_info(expense)})

    @http.route('/api/mech/expenses/<int:expense_id>/resubmit', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def resubmit_expense(self, expense_id, **kw):
        kw = _params(kw)
        employee, error = _get_employee(kw)
        if error:
            return error
        expense, error = _find_claim(employee, expense_id)
        if error:
            return error
        if expense.state != 'refused':
            return _response(False, 409, {'message': 'Only a refused claim can be sent again'})
        savepoint = request.env.cr.savepoint(flush=True)
        try:
            expense._do_reset_approval()
            error = _save_changes(kw, employee, expense)
            if not error and not _submit_expense(expense):
                error = _response(False, 400, {'message': 'The claim could not be sent for approval. '
                                                          'Please contact HR'})
            savepoint.close(rollback=bool(error))
        except (UserError, ValidationError) as exc:
            savepoint.close(rollback=True)
            return _response(False, 400, {'message': str(exc)})
        except Exception:
            savepoint.close(rollback=True)
            raise
        return error or _response(True, 200, {'expense': _claim_info(expense)})

    @http.route('/api/mech/expenses/<int:expense_id>/withdraw', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def withdraw_expense(self, expense_id, **kw):
        employee, error = _get_employee(_params(kw))
        if error:
            return error
        expense, error = _find_claim(employee, expense_id)
        if error:
            return error
        if expense.state not in PENDING_STATES:
            return _response(False, 409, {'message': 'This claim was already decided and cannot be withdrawn'})
        try:
            with request.env.cr.savepoint():
                expense.unlink()
        except (UserError, ValidationError) as exc:
            return _response(False, 400, {'message': str(exc)})
        return _response(True, 200, {'message': 'Claim withdrawn'})

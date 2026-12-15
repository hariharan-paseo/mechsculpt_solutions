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

from .api_mech import _response, _body, _json_api
from .api_employee import _current_employee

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


def _claim_info(exp):
    job = exp.job_id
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
    }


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
            exp = expense
            if expense.employee_id.user_id:
                exp = expense.with_user(expense.employee_id.user_id)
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

        domain = [
            ('employee_id', '=', employee.id),
            ('company_id', '=', employee.company_id.id),
        ]
        if date_from:
            domain.append(('date', '>=', date_from))
        if date_to:
            domain.append(('date', '<=', date_to))

        expenses = request.env['hr.expense'].sudo().search(
            domain, order='date desc, id desc'
        )

        # Summary always covers the whole period, not just this page
        totals = {'pending': 0.0, 'approved': 0.0, 'paid': 0.0, 'refused': 0.0}
        for exp in expenses:
            totals[_status(exp.state)] += exp.total_amount or 0.0

        currency = employee.company_id.currency_id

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

        products = request.env['product.product'].sudo().search([
            ('can_be_expensed', '=', True),
            '|',
            ('company_id', '=', False),
            ('company_id', '=', employee.company_id.id),
        ], order='name')

        return _response(True, 200, {
            'categories': [
                {'id': p.id, 'name': p.name} for p in products
            ],
            'count': len(products),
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

        company = employee.company_id

        # ---- category (expense product)
        try:
            category_id = int(kw.get('category_id') or 0)
        except (TypeError, ValueError):
            category_id = 0
        if category_id <= 0:
            return _response(False, 400, {'message': 'category_id is required'})

        product = request.env['product.product'].sudo().search([
            ('id', '=', category_id),
            ('can_be_expensed', '=', True),
            '|',
            ('company_id', '=', False),
            ('company_id', '=', company.id),
        ], limit=1)
        if not product:
            return _response(False, 404, {'message': 'Category not found'})

        # ---- amount
        try:
            amount = float(kw.get('amount'))
        except (TypeError, ValueError):
            amount = 0.0
        if not 0 < amount < 1e9:
            return _response(False, 400, {
                'message': 'amount must be a number greater than 0'
            })

        # ---- date (default today)
        if kw.get('date'):
            exp_date = _parse_date(kw.get('date'))
            if not exp_date:
                return _response(False, 400, {
                    'message': 'date must be YYYY-MM-DD'
                })
        else:
            exp_date = fields.Date.today()

        # ---- job order (name like attendance, or numeric id)
        job = False
        job_ref = kw.get('job_id')
        if job_ref not in (None, '', False):
            Job = request.env['account.analytic.account'].sudo()
            company_domain = ['|', ('company_id', '=', False), ('company_id', '=', company.id)]
            if isinstance(job_ref, int) and not isinstance(job_ref, bool):
                job = Job.search([('id', '=', job_ref)] + company_domain, limit=1)
            elif str(job_ref).strip().isdigit():
                job = Job.search(['|', ('id', '=', int(str(job_ref).strip())),
                                  ('name', '=', str(job_ref).strip())] + company_domain, limit=1)
            else:
                job = Job.search([('name', '=', str(job_ref).strip())] + company_domain, limit=1)
            if not job:
                return _response(False, 404, {'message': 'Job order not found'})

        # ---- receipt (optional)
        receipt_vals, error = _read_receipt(kw)
        if error:
            return error

        description = (kw.get('description') or '').strip() or product.name

        vals = {
            'name': description,
            'employee_id': employee.id,
            'company_id': company.id,
            'product_id': product.id,
            'total_amount_currency': amount,
            'date': exp_date,
            'payment_mode': 'own_account',
            'job_id': job.id if job else False,
        }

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
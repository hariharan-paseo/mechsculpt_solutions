# -*- coding: utf-8 -*-
"""
MechSculpt ESS - Approvals menu (new in 20.0.1.31.0)        Bearer <employee accessToken>

GET  /api/mech/approvals/summary                     pending count per enabled module
GET  /api/mech/approvals/<module>?page=1&limit=20    pending requests assigned to me
     crm only: &state=submitted|approved|rejected &date_from= &date_to= (or &month=YYYY-MM) &salesperson_id=5,8
GET  /api/mech/approvals/crm/salespersons            employees ticked Is Salesperson, for the filter
GET  /api/mech/approvals/<module>/<id>               one of them, with its details and files
GET  /api/mech/approvals/<module>/<id>/attachments/<attachment_id>      download a file
POST /api/mech/approvals/<module>/<id>/approve       {} (overtime: "approved_hours"; expense: "confirm_duplicate")
POST /api/mech/approvals/<module>/<id>/reject        {"reason": "..."}

<module> = crm | overtime | leave | expense. Rules: models/mobile_approval.py.
"""
import logging
from datetime import datetime, time, timedelta

from odoo import http
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.http import request
from odoo.tools import html2plaintext

from ..models.mobile_approval import MODEL_NAMES, MODULES
from .api_mech import _response, _body, _json_api, _pagination, _page_info
from .api_employee import _current_employee, _iso, _to_bool
from .api_ess_common import _gst_status, _to_utc

_logger = logging.getLogger(__name__)

REASON_MAX = 500
MODULE_NAMES = dict(MODULES)
PATH = '/api/mech/approvals'
ROUTE = dict(type='http', auth='public', csrf=False, cors='*', save_session=False)


def _approver(kw, module=None):
    """(employee, user, None) or (None, None, error_response)."""
    _record, employee, error = _current_employee(kw)
    if error:
        return None, None, error
    codes = employee._mobile_approval_codes()
    if not codes:
        return None, None, _response(False, 403, {'message': "Approvals are not enabled for you"})
    if module is not None:
        if module not in MODEL_NAMES:
            return None, None, _response(False, 404, {
                'message': "module must be crm, overtime, leave or expense"})
        if module not in codes:
            return None, None, _response(False, 403, {
                'message': "%s approvals are not enabled for you" % MODULE_NAMES[module]})
    user = employee.sudo().user_id
    if not user or not user.active:
        return None, None, _response(False, 403, {
            'message': "Your employee profile has no Odoo user for approvals. Please contact HR"})
    return employee, user, None


def _find(module, user, record_id):
    """The pending request of this approver: (record, None) or (None, error_response)."""
    Approval = request.env['mech.approval']
    record = request.env[MODEL_NAMES[module]].sudo().browse(record_id).exists()
    if record and record in Approval._pending(module, user):
        return record, None
    if record and Approval._is_assigned(record, module, user):
        return None, _response(False, 409, {'message': "This request is no longer waiting for your approval"})
    return None, _response(False, 404, {'message': "Request not found"})


CRM_STATES = {'submitted': "Pending", 'approved': "Approved", 'rejected': "Rejected"}


def _salesperson_domain(user):
    return [('is_crm_salesperson', '=', True), ('company_id', 'in', user.company_ids.ids)]


def _crm_filters(employee, kw):
    """(state, extra domain, None) or (None, None, error). Calendar = day the RFQ was submitted."""
    fail = lambda message: (None, None, _response(False, 400, {'message': message}))
    state = str(kw.get('state') or 'submitted').strip().lower()
    if state not in CRM_STATES:
        return fail("state must be submitted, approved or rejected")
    first = last = None
    try:
        month = str(kw.get('month') or '').strip()
        if month:
            first = datetime.strptime(month, '%Y-%m').date()
            last = (first + timedelta(days=31)).replace(day=1) - timedelta(days=1)
        if kw.get('date_from'):
            first = datetime.strptime(str(kw['date_from']).strip(), '%Y-%m-%d').date()
        if kw.get('date_to'):
            last = datetime.strptime(str(kw['date_to']).strip(), '%Y-%m-%d').date()
    except ValueError:
        return fail("Use date_from / date_to as YYYY-MM-DD and month as YYYY-MM")
    if first and last and first > last:
        return fail("date_from cannot be after date_to")
    domain = []
    if first:
        domain.append(('rfq_submitted_on', '>=', _to_utc(employee, datetime.combine(first, time.min))))
    if last:
        domain.append(('rfq_submitted_on', '<', _to_utc(employee, datetime.combine(last + timedelta(days=1), time.min))))
    ids = [part.strip() for part in str(kw.get('salesperson_id') or '').split(',') if part.strip()]
    if ids:
        if not all(part.isdigit() for part in ids):
            return fail("salesperson_id must be a number, or numbers separated by commas")
        ids = [int(part) for part in ids]
        # no Sales Person on the RFQ: the employee who submitted it from the app counts
        domain += ['|', ('sales_employee_id', 'in', ids),
                   '&', ('sales_employee_id', '=', False), ('mech_submitted_by_id', 'in', ids)]
    return state, domain, None


def _crm_records(user, state, extra):
    Lead = request.env['crm.lead'].sudo()
    order = 'id' if state == 'submitted' else 'rfq_submitted_on desc, id desc'
    return Lead.search(request.env['mech.approval']._crm_domain(user, state) + extra, order=order)


def _find_readable(module, user, record_id):
    """Like _find, but decided RFQs of this approver can be opened too (history tabs)."""
    if module == 'crm':
        Approval = request.env['mech.approval']
        for state in ('approved', 'rejected'):
            record = request.env['crm.lead'].sudo().search(
                Approval._crm_domain(user, state) + [('id', '=', record_id)], limit=1)
            if record:
                return record, None
    return _find(module, user, record_id)


def _named(record):
    return {'id': record.id, 'name': record.display_name} if record else None


def _person(employee):
    return {'id': employee.id, 'name': employee.name,
            'jobTitle': employee.job_title or employee.job_id.name or None,
            'department': employee.department_id.name or None} if employee else None


def _day(value):
    return value.isoformat() if value else None


def _money(amount, currency):
    return {'amount': round(amount or 0.0, 2), 'currency': currency.name or None,
            'currencySymbol': currency.symbol or None}


def _files(record, module):
    files = request.env['ir.attachment'].sudo().search([
        ('res_model', '=', record._name), ('res_id', '=', record.id), ('res_field', '=', False)])
    if module == 'leave' and 'supporting_document_ids' in record._fields:
        files |= record.supporting_document_ids
    return files.sorted('id')


def _item(record, module):
    """Card of the list. The same keys for every module."""
    record = record.sudo()
    if module == 'crm':
        employee = (record.mech_submitted_by_id or record.sales_employee_id
                    or record.user_id.with_company(record.company_id).employee_id)
        data = {'reference': record.rfq_sequence or None, 'title': record.name,
                'subtitle': record.partner_id.display_name or record.partner_name or None,
                'requestedOn': _iso(record.rfq_submitted_on or record.create_date),
                'date': _day(record.date_deadline),
                'amount': _money(record.expected_revenue, record.company_id.currency_id)
                if record.expected_revenue else None,
                'hours': None, 'status': 'pending' if record.rfq_approval_state == 'submitted'
                else record.rfq_approval_state, 'statusLabel': CRM_STATES[record.rfq_approval_state],
                'salesperson': _named(record.sales_employee_id)}
    elif module == 'overtime':
        employee = record.employee_id
        data = {'reference': record.name, 'title': employee.name,
                'subtitle': record.reason or record.site or record.job_number.display_name or None,
                'requestedOn': _iso(record.create_date), 'date': _day(record.date),
                'amount': None, 'hours': round(record.hours, 2), 'status': 'pending', 'statusLabel': "Pending"}
    elif module == 'leave':
        employee = record.employee_id
        second = record.state == 'validate1'
        data = {'reference': None, 'title': record.work_entry_type_id.name,
                'subtitle': '%s · %s' % (record._mech_period(), record.duration_display),
                'requestedOn': _iso(record.create_date), 'date': _day(record.request_date_from),
                'amount': None, 'hours': None, 'status': 'pending',
                'statusLabel': "Second approval" if second else "Pending"}
    else:
        employee = record.mobile_submitted_by_id or record.employee_id
        data = {'reference': record.mobile_claim_number or None, 'title': record.name,
                'subtitle': record.product_id.name or None,
                'requestedOn': _iso(record.create_date), 'date': _day(record.date),
                'amount': _money(record.total_amount_currency, record.currency_id),
                'hours': None, 'status': 'pending', 'statusLabel': "Pending"}
    return dict(data, id=record.id, module=module, requestedBy=_person(employee),
                company=_named(record.company_id if module != 'leave' else record.employee_id.company_id))


def _details(record, module):
    record = record.sudo()
    if module == 'crm':
        return {'customer': _named(record.partner_id), 'customerName': record.partner_name or None,
                'contactName': record.contact_name or None, 'phone': record.phone or None,
                'email': record.email_from or None, 'deadline': _day(record.date_deadline),
                'salesperson': record.sales_employee_id.name or record.user_id.name or None,
                'remarks': (html2plaintext(record.description).strip() or None) if record.description else None,
                'resubmitCount': record.rfq_resubmit_count,
                'decidedBy': (record.rfq_approved_by_id.name or None)
                if record.rfq_approval_state == 'approved' else None}
    if module == 'overtime':
        return {'start': _iso(record.start_datetime), 'end': _iso(record.end_datetime),
                'hours': round(record.hours, 2), 'approvedHours': round(record.approved_hours or record.hours, 2),
                'dayType': record.day_type, 'site': record.site or None, 'reason': record.reason or None,
                'job': _named(record.job_number), 'task': _named(record.task_id)}
    if module == 'leave':
        return {'leaveType': record.work_entry_type_id.name, 'dateFrom': _day(record.request_date_from),
                'dateTo': _day(record.request_date_to), 'numberOfDays': round(record.number_of_days, 2),
                'numberOfHours': round(record.number_of_hours, 2), 'duration': record.duration_display,
                'reason': record.private_name or None, 'validationType': record.validation_type,
                'firstApprovedBy': record.first_approver_id.name or None}
    return {'category': record.product_id.name or None, 'expenseDate': _day(record.date),
            'amount': _money(record.total_amount_currency, record.currency_id),
            'paidBy': 'Company' if record.payment_mode == 'company_account' else 'Employee',
            'paymentMethod': record.payment_method_line_id.name
            if record.payment_mode == 'company_account' else None,
            'purchasePerson': _person(record.mobile_purchase_person_id or record.employee_id),
            'vendor': _named(record.vendor_id), 'invoiceNumber': record.mobile_invoice_number or None,
            'job': _named(record.job_id), 'notes': record.description or None,
            'gstStatus': _gst_status(record.gst_status)}


def _full(record, module):
    base = '%s/%s/%d/attachments' % (PATH, module, record.id)
    return dict(_item(record, module), details=_details(record, module), attachments=[{
        'id': f.id, 'name': f.name, 'mimetype': f.mimetype, 'size': f.file_size,
        'url': '%s/%d' % (base, f.id)} for f in _files(record, module)])


def _decide(module, record_id, kw, action):
    employee, user, error = _approver(kw, module)
    if error:
        return error
    record, error = _find(module, user, record_id)
    if error:
        return error
    body = _body()
    Approval = request.env['mech.approval']
    approved_hours = None
    if action == 'reject':
        reason = str(body.get('reason') or '').strip()
        if not reason:
            return _response(False, 400, {'message': "Please enter the reason for rejecting"})
        if len(reason) > REASON_MAX:
            return _response(False, 400, {'message': "reason can be at most %d characters" % REASON_MAX})
    elif module == 'overtime' and body.get('approved_hours') not in (None, ''):
        try:
            approved_hours = float(body['approved_hours'])
        except (TypeError, ValueError):
            approved_hours = 0.0
        if not 0 < approved_hours <= 24:
            return _response(False, 400, {'message': "approved_hours must be a number from 0 to 24"})
    try:
        with request.env.cr.savepoint():
            if action == 'reject':
                Approval._reject(record, module, user, reason)
                result = True
            else:
                result = Approval._approve(record, module, user, approved_hours=approved_hours,
                                           confirm_duplicate=_to_bool(body.get('confirm_duplicate')) is True)
    except AccessError as exc:
        _logger.warning("Approval %s %s by %s refused: %s", module, record_id, user.login, exc)
        return _response(False, 403, {'message': "Your Odoo user has no permission for this. Please contact HR"})
    except (UserError, ValidationError) as exc:
        return _response(False, 400, {'message': str(exc.args[0] if exc.args else exc)})
    if result == 'duplicate':
        return _response(False, 409, {
            'message': "A similar expense already exists. Send confirm_duplicate: true to approve anyway",
            'duplicate': True})
    record = record.sudo()
    if action == 'reject':
        status, message = 'rejected', "Request rejected"
    elif module == 'leave' and record.state == 'validate1':
        status, message = 'second_approval', "Approved. It now waits for the second approval"
    else:
        status, message = 'approved', "Request approved"
    return _response(True, 200, {
        'message': message, 'id': record.id, 'module': module, 'status': status,
        'pendingCount': len(Approval._pending(module, user))})


class MechApprovalController(http.Controller):

    @http.route(PATH + '/summary', methods=['GET'], **ROUTE)
    @_json_api
    def approval_summary(self, **kw):
        employee, _user, error = _approver(kw)
        if error:
            return error
        counts = request.env['mech.approval']._pending_counts(employee)
        return _response(True, 200, {
            'message': "Approvals fetched successfully",
            'total': sum(counts.values()),
            'modules': [{'module': code, 'name': MODULE_NAMES[code], 'pendingCount': count}
                        for code, count in counts.items()]})

    @http.route(PATH + '/crm/salespersons', methods=['GET'], **ROUTE)
    @_json_api
    def approval_salespersons(self, **kw):
        _employee, user, error = _approver(kw, 'crm')
        if error:
            return error
        people = request.env['hr.employee'].sudo().search(_salesperson_domain(user), order='name, id')
        return _response(True, 200, {
            'message': "Salespersons fetched successfully",
            'salespersons': [{'id': p.id, 'name': p.name, 'jobTitle': p.job_title or p.job_id.name or None,
                              'company': _named(p.company_id)} for p in people],
            'count': len(people)})

    @http.route(PATH + '/<string:module>', methods=['GET'], **ROUTE)
    @_json_api
    def approval_list(self, module, **kw):
        _employee, user, error = _approver(kw, module)
        if error:
            return error
        page, limit, offset, error = _pagination(kw)
        if error:
            return error
        extra_data = {}
        if module == 'crm':
            state, extra, error = _crm_filters(_employee, kw)
            if error:
                return error
            records = _crm_records(user, state, extra)
            extra_data = {'state': state, 'stateCounts': {
                key: len(_crm_records(user, key, extra)) for key in CRM_STATES}}
        else:
            records = request.env['mech.approval']._pending(module, user)
        return _response(True, 200, {
            'message': "Approvals fetched successfully",
            'module': module, **extra_data,
            'items': [_item(r, module) for r in records[offset:offset + limit]],
            'pagination': _page_info(page, limit, len(records))})

    @http.route(PATH + '/<string:module>/<int:record_id>', methods=['GET'], **ROUTE)
    @_json_api
    def approval_detail(self, module, record_id, **kw):
        _employee, user, error = _approver(kw, module)
        if error:
            return error
        record, error = _find_readable(module, user, record_id)
        if error:
            return error
        return _response(True, 200, {'message': "Request fetched successfully", 'item': _full(record, module)})

    @http.route(PATH + '/<string:module>/<int:record_id>/attachments/<int:attachment_id>',
                methods=['GET'], **ROUTE)
    @_json_api
    def approval_attachment(self, module, record_id, attachment_id, **kw):
        _employee, user, error = _approver(kw, module)
        if error:
            return error
        record, error = _find_readable(module, user, record_id)
        if error:
            return error
        attachment = _files(record, module).filtered(lambda a: a.id == attachment_id)
        if not attachment:
            return _response(False, 404, {'message': "File not found"})
        return request.env['ir.binary'].sudo()._get_stream_from(attachment).get_response(as_attachment=True)

    @http.route(PATH + '/<string:module>/<int:record_id>/approve', methods=['POST'], **ROUTE)
    @_json_api
    def approval_approve(self, module, record_id, **kw):
        return _decide(module, record_id, kw, 'approve')

    @http.route(PATH + '/<string:module>/<int:record_id>/reject', methods=['POST'], **ROUTE)
    @_json_api
    def approval_reject(self, module, record_id, **kw):
        return _decide(module, record_id, kw, 'reject')

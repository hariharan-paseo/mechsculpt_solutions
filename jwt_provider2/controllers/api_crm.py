# -*- coding: utf-8 -*-
"""
CRM opportunity (RFQ) APIs for the mobile app.
    header  Authorization: Bearer <accessToken>   (employee login token)

POST  /api/mech/crm/opportunity                          create (returns rfq_sequence)
GET   /api/mech/crm/opportunities                        list   ?page=1&limit=20&q=&mine=true&company_id=&stage_id=&status=open|won|lost
GET   /api/mech/crm/opportunity/<id>                     details (for the edit screen)
POST  /api/mech/crm/opportunity/<id>/update              update (PATCH / PUT also accepted)
GET   /api/mech/crm/opportunity/<id>/attachment/<att_id> open / download one file

New in 20.0.1.8.0 (MechSculpt hand-off of 7 Dec 2026, CRM stage tabs):
GET   /api/mech/crm/opportunities/stage-counts           tab counts ?month=2026-11 (same filters as the list)
GET   /api/mech/crm/opportunities?stage=rejected&month=  list of one tab (stage = app stage, see below)
POST  /api/mech/crm/opportunity/<id>/resubmit            Rejected > Edit & resubmit (rejected -> submitted)
POST  /api/mech/crm/opportunity/<id>/deadline-extension  {"new_deadline": "2026-12-15", "reason": "..."}

App stage ("app_stage", one tab each), from paseo_ms_target:
    submitted  -> waiting for the RFQ approver          approved -> approved internally
    rejected   -> sent back by the approver (fix + resubmit; NOT lost)
    lost       -> Odoo lost (archived + lost reason)    quoted   -> a quotation was sent
    sale_order -> a sales order is confirmed
Editing an approved RFQ sends it back to "submitted" (re-approval).

Create body as JSON (files as base64):
    {
      "company_id": 1,
      "description": "SKY MARINE- Fabrication & Supply of Main Deck Frame As per Drg- 1 Set",
      "contact_name": "Vignesh R",
      "phone": "98400 12345",
      "email": "vignesh.r@perungudihydraulics.com",
      "remarks": "Customer needs the quote by Friday. Site measurement done.",
      "attachments": [
        {"name": "Main-Deck-Frame-Drg.pdf", "data": "<base64 or data: URI>"},
        {"name": "Site-photo-01.jpg",       "data": "<base64 or data: URI>"}
      ]
    }
or multipart/form-data: the same text fields as form fields and each file in an
"attachments" part (repeat the part for more files).

Update takes the same fields; only the fields that are sent are changed.
"remove_attachment_ids": [901] removes files, "attachments" adds new ones.

"partner_id" (optional) links a contact picked from GET /api/mech/contacts.
Contact person, phone and email that are not sent are then filled from that
contact by Odoo. Without partner_id, "contact_name" and "phone" are required and
a new contact (individual) is created from them and linked to the opportunity.
Note: as in the Odoo form, a phone / email sent for a linked contact that
differs from the contact's own is also written to the contact.

"rfq_deadline" (update only, YYYY-MM-DD, today or later) changes the RFQ deadline.
On create it is set by Odoo: creation date + "RFQ Deadline (Days)" of CRM settings.
Changing it on a lost opportunity revives it in the Qualified stage.

Every update is logged in the chatter with the old and new value of each field.

"Submitted by" is the logged-in employee (from the token), not an input.
The RFQ number comes from the custom rfq_sequence field of crm.lead.

Which opportunities an employee sees (list, details, update) - changed in 20.0.1.8.0:
    only the employee's own RFQs: the ones the employee submitted from the app, or where the
    employee is the salesperson. System parameter jwt_provider2.crm_visibility = company
    restores the old rule (opportunities of the employee's company + the ones submitted).
Won opportunities can be viewed but not updated. Lost ones are listed too and can be
updated (a new rfq_deadline revives them).

Every response: {"success": true/false, "statusCode": <code>, "data": {...}}
"""
import base64
import binascii
import logging
import os
import re
from collections import Counter
from datetime import date, datetime, timedelta

from markupsafe import Markup

from odoo import _, http
from odoo.http import request
from odoo import fields
from odoo.tools import format_date, html2plaintext, plaintext2html
from odoo.tools.mimetypes import guess_mimetype

from .. import util
from .api_mech import _response, _body, _json_api, _pagination, _page_info, _search_term
from .api_employee import _current_employee, _iso, _to_bool, _input
from .api_contact import _find_contact, _partner_phone
from .api_ess_common import _local_today, _to_local, _to_utc

_logger = logging.getLogger(__name__)

RFQ_FIELD = 'rfq_sequence'
# fields / methods added to crm.lead by paseo_ms_target that these APIs need
REQUIRED_LEAD_FIELDS = (RFQ_FIELD, 'is_sale_confirmed', 'rfq_app_stage', 'rfq_approval_state')
DEADLINE_NAMES = ('rfq_deadline', 'rfqDeadline', 'deadline', 'date_deadline', 'dateDeadline')
STATUS_VALUES = ('open', 'won', 'lost')

VISIBILITY_PARAM = 'jwt_provider2.crm_visibility'      # "own" (default) or "company"

# App stage tabs, in the order of the CRM screen: key -> (label, colour)
APP_STAGES = {
    'submitted': ("Submitted", '#16A34A'),     # green
    'approved': ("Approved", '#2563EB'),       # blue
    'rejected': ("Rejected", '#DC2626'),       # red
    'lost': ("Lost", '#6B7280'),               # grey
    'quoted': ("Quoted", '#7C3AED'),           # purple
    'sale_order': ("Sale order", '#EA580C'),   # orange
}
# stages the employee can't edit from the app, with the text the details screen shows
LOCKED_REASONS = {
    'lost': "This RFQ is lost. You can request a deadline extension to reopen it",
    'quoted': "A quotation has been sent to the customer. Please contact Sales to change this RFQ",
    'sale_order': "The sale order is confirmed. This RFQ can't be changed",
}
EXTENSION_REASON_MAX_LENGTH = 500
NEW_DEADLINE_NAMES = ('new_deadline', 'newDeadline', 'requested_deadline', 'requestedDeadline') + DEADLINE_NAMES

DESCRIPTION_MAX_LENGTH = 500
CONTACT_MAX_LENGTH = 128
REMARKS_MAX_LENGTH = 2000

# input field -> accepted names (snake_case and camelCase like the other APIs)
FIELD_NAMES = {
    'description': ('description', 'name', 'title'),
    'contact_name': ('contact_name', 'contactName', 'contact_person', 'contactPerson'),
    'phone': ('phone', 'mobile', 'contact_phone', 'contactPhone', 'phone_number', 'phoneNumber',
              'mobile_number', 'mobileNumber', 'contact_number', 'contactNumber', 'phone_no', 'phoneNo'),
    'email': ('email', 'email_from', 'emailFrom', 'contact_email', 'contactEmail', 'email_id', 'emailId'),
    'remarks': ('remarks', 'remark', 'note', 'notes'),
}

MAX_FILES = 10                              # new files per request
MAX_FILE_BYTES = 10 * 1024 * 1024           # "max 10 MB" in the app
ALLOWED_EXTENSIONS = {
    # camera / gallery
    'jpg', 'jpeg', 'png', 'gif', 'webp', 'heic', 'heif', 'bmp',
    # documents and drawings
    'pdf', 'doc', 'docx', 'xls', 'xlsx', 'csv', 'txt', 'dwg', 'dxf',
}
BLOCKED_MIMETYPES = {                       # could run script when opened in a browser
    'text/html', 'application/xhtml+xml', 'image/svg+xml',
    'text/xml', 'application/xml', 'application/javascript', 'text/javascript',
}
EXTENSION_BY_MIMETYPE = {
    'image/jpeg': 'jpg', 'image/png': 'png', 'image/gif': 'gif', 'image/webp': 'webp',
    'application/pdf': 'pdf',
}


# ---------------------------------------------------------------------------
# input helpers
# ---------------------------------------------------------------------------
def _request_body():
    '''JSON body, or {} for multipart/form posts (their fields are in kw).'''
    return _body() if request.httprequest.mimetype == 'application/json' else {}


def _present(body, kw, names):
    '''(True, text) when one of the names was sent (even empty), else (False, None).'''
    for source in (body, kw):
        for name in names:
            if name in source and not hasattr(source[name], 'filename'):
                value = source[name]
                return True, '' if value is None else str(value).strip()
    return False, None


def _read_fields(body, kw):
    '''
    The text fields that were sent, checked one by one.

    Returns ({field: value}, None) or (None, error_response).
    Required-field checks are done later by _check_required().
    '''
    values = {}
    for field, names in FIELD_NAMES.items():
        sent, value = _present(body, kw, names)
        if sent:
            values[field] = value.lower() if field == 'email' else value

    limits = (('description', DESCRIPTION_MAX_LENGTH, "Description"),
              ('contact_name', CONTACT_MAX_LENGTH, "Contact person"),
              ('remarks', REMARKS_MAX_LENGTH, "Remarks"))
    for field, limit, label in limits:
        if len(values.get(field) or '') > limit:
            return None, _response(False, 400, {'message': "%s can be at most %d characters" % (label, limit)})
    if values.get('phone') and not _valid_phone(values['phone']):
        return None, _response(False, 400, {'message': "Please enter a valid phone number"})
    if values.get('email') and not util.is_valid_email(values['email']):
        return None, _response(False, 400, {'message': "Please enter a valid email address"})
    return values, None


def _check_required(values, partner=None):
    '''values = the final state of the opportunity (after an update is applied).'''
    if not values.get('description'):
        return _response(False, 400, {'message': "Please enter a description"})
    # if not values.get('contact_name'):
    #     if partner and partner.is_company:
    #         return _response(False, 400, {'message': "%s is a company. Please enter the contact person"
    #                                                  % partner.name})
    #     return _response(False, 400, {'message': "Please enter the contact person"})
    if not values.get('phone') and not values.get('email'):
        if partner:
            return _response(False, 400, {'message': "%s has no phone or email in Odoo. "
                                                     "Please enter the contact's phone or email"
                                                     % partner.display_name})
        return _response(False, 400, {'message': "Please enter the contact's phone or email"})
    return None


def _check_new_contact(values):
    '''Without partner_id a contact is created: it needs a name and a phone number.'''
    if not values.get('contact_name'):
        return _response(False, 400, {'message': "Please enter the contact person"})
    if not values.get('phone'):
        return _response(False, 400, {'message': "Please enter the contact's phone number"})
    return None


def _create_partner(values, company):
    '''New individual contact from the typed contact person, phone and email.'''
    Partner = request.env['res.partner'].sudo().with_company(company)
    vals = {
        'name': values['contact_name'],
        'type': 'contact',          # no VAT, so Odoo files it as an individual (not a company)
        'phone': values.get('phone') or False,
        'email': values.get('email') or False,
        'company_id': company.id,
    }
    if 'customer_rank' in Partner._fields:
        vals['customer_rank'] = 1
    return Partner.create(vals)


def _read_deadline(body, kw):
    '''
    "rfq_deadline" from the request (YYYY-MM-DD, today or later).

    Returns (sent, date, error_response).
    '''
    sent, value = _present(body, kw, DEADLINE_NAMES)
    if not sent:
        return False, None, None
    if not value:
        return True, None, _response(False, 400, {'message': "The RFQ deadline can't be removed"})
    try:
        deadline = date.fromisoformat(value[:10])
    except ValueError:
        return True, None, _response(False, 400, {'message': "rfq_deadline must be in YYYY-MM-DD format"})
    if deadline < fields.Date.context_today(request.env.user):
        return True, None, _response(False, 400, {'message': "The RFQ deadline can't be in the past"})
    return True, deadline, None


def _partner_defaults(partner):
    '''What Odoo itself copies from a contact onto the opportunity.'''
    if not partner:
        return {}
    return {
        'contact_name': '' if partner.is_company else (partner.name or ''),
        'phone': _partner_phone(partner),
        'email': (partner.email or '').lower(),
    }


def _read_partner(body, kw, company):
    '''
    "partner_id" from the request.

    Returns (sent, partner, error_response). sent=False when it wasn't in the
    request; partner is an empty recordset when it was sent empty (unlink).
    '''
    sent, value = _present(body, kw, ('partner_id', 'partnerId', 'contact_id', 'contactId'))
    empty = request.env['res.partner'].sudo().browse()
    if not sent or value.lower() in ('', '0', 'null', 'false'):
        return sent, empty, None
    partner, error = _find_contact(value, company)
    return sent, partner, error


def _lead_vals(values):
    '''API field names -> crm.lead field values.'''
    mapping = {'description': 'name', 'contact_name': 'contact_name',
               'phone': 'phone', 'email': 'email_from'}
    vals = {mapping[k]: (v or False) for k, v in values.items() if k in mapping}
    if 'remarks' in values:
        vals['description'] = plaintext2html(values['remarks']) if values['remarks'] else False
    return vals


def _valid_phone(phone):
    if not re.fullmatch(r'[0-9+\-() ]+', phone):
        return False
    return 6 <= len(re.sub(r'\D', '', phone)) <= 15


def _id_list(body, kw, *names):
    '''[1, 2] from JSON, or "1,2" from a form field. Returns (ids, error_response).'''
    value = None
    for source in (body, kw):
        for name in names:
            if source.get(name) not in (None, ''):
                value = source[name]
                break
        if value is not None:
            break
    if value is None:
        return [], None
    items = value if isinstance(value, list) else str(value).split(',')
    items = [str(item).strip() for item in items if str(item).strip()]
    if not all(item.isdigit() for item in items):
        return None, _response(False, 400, {'message': "%s must be a list of numbers" % names[0]})
    return sorted({int(item) for item in items}), None


# ---------------------------------------------------------------------------
# attachments
# ---------------------------------------------------------------------------
def _check_file(name, raw, index):
    '''Returns (clean_name, None) or (None, error_message).'''
    label = name or "File %d" % index
    if not raw:
        return None, "%s is empty" % label
    if len(raw) > MAX_FILE_BYTES:
        return None, "%s is larger than 10 MB" % label

    mimetype = guess_mimetype(raw, default='application/octet-stream')
    if mimetype in BLOCKED_MIMETYPES:
        return None, "%s: this file type is not allowed" % label

    name = os.path.basename((name or '').replace('\\', '/')).strip()[:200]
    ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
    if not ext:                                         # e.g. camera photo without a name
        ext = EXTENSION_BY_MIMETYPE.get(mimetype, '')
        name = '%s.%s' % (name or 'attachment-%d' % index, ext) if ext else name
    if ext not in ALLOWED_EXTENSIONS:
        return None, ("%s: only images, PDF, Word, Excel, CSV, TXT, DWG and DXF files can be attached"
                      % label)
    return name, None


def _read_attachments(body):
    '''
    Files from the JSON body ("attachments": [{"name", "data"}]) or from
    multipart parts named "attachments" / "attachments[]" / "files".

    Returns ([(name, raw_bytes)], None) or (None, error_response).
    '''
    files = []

    # multipart/form-data
    for part in ('attachments', 'attachments[]', 'files', 'files[]'):
        for storage in request.httprequest.files.getlist(part):
            if not storage or not storage.filename:
                continue
            files.append((storage.filename, storage.read(MAX_FILE_BYTES + 1)))

    # JSON with base64
    items = body.get('attachments') or body.get('files') or []
    if items and not isinstance(items, list):
        return None, _response(False, 400, {'message': "attachments must be a list"})
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            return None, _response(False, 400, {'message': "Each attachment must have a name and data"})
        data = item.get('data') or item.get('datas') or item.get('base64') or ''
        if not isinstance(data, str) or not data.strip():
            return None, _response(False, 400, {'message': "Attachment %d has no data" % index})
        data = data.strip()
        if data.startswith('data:'):
            data = data.split(',', 1)[-1]
        try:
            raw = base64.b64decode(re.sub(r'\s+', '', data), validate=True)
        except (binascii.Error, ValueError):
            return None, _response(False, 400, {'message': "Attachment %d is not valid base64" % index})
        files.append((str(item.get('name') or item.get('filename') or ''), raw))

    if len(files) > MAX_FILES:
        return None, _response(False, 400, {'message': "You can attach up to %d files at a time" % MAX_FILES})

    checked = []
    for index, (name, raw) in enumerate(files, start=1):
        name, message = _check_file(name, raw, index)
        if message:
            return None, _response(False, 400, {'message': message})
        checked.append((name, raw))
    return checked, None


def _attachment_domain(lead_ids):
    return [('res_model', '=', 'crm.lead'), ('res_id', 'in', list(lead_ids)), ('res_field', '=', False)]


def _lead_attachments(lead):
    return request.env['ir.attachment'].sudo().search(_attachment_domain([lead.id]), order='id asc')


def _save_attachments(lead, files):
    Attachment = request.env['ir.attachment'].sudo()
    attachments = Attachment
    for name, raw in files:
        attachments |= Attachment.create({
            'name': name,
            'raw': raw,
            'res_model': 'crm.lead',
            'res_id': lead.id,
            'company_id': lead.company_id.id or False,
        })
    return attachments


# ---------------------------------------------------------------------------
# which opportunities the employee may see / change
# ---------------------------------------------------------------------------
def _leads():
    # lost opportunities are archived: include them, _scope_domain() decides what is shown
    Lead = request.env['crm.lead'].sudo().with_context(active_test=False)
    missing = [f for f in REQUIRED_LEAD_FIELDS if f not in Lead._fields]
    if missing:
        _logger.error("crm.lead has no %s field: is paseo_ms_target installed and up to date?",
                      ', '.join(missing))
        return None, _response(False, 503, {'message': "RFQ numbering is not set up. Please contact your admin"})
    return Lead, None


def _scope_domain(employee):
    '''
    The employee's own opportunities: submitted from the app by the employee, or with the
    employee as salesperson ("Security: employees see only their own RFQs and files").
    With jwt_provider2.crm_visibility = company: every opportunity of the employee's company too.
    Active and lost ones (archived for another reason, e.g. merged, stay hidden).
    '''
    visibility = (request.env['ir.config_parameter'].sudo().get_str(VISIBILITY_PARAM) or 'own').strip().lower()
    if visibility == 'company':
        who = ['|', ('company_id', '=', employee.company_id.id), ('mech_submitted_by_id', '=', employee.id)]
    else:
        who = ['|', ('mech_submitted_by_id', '=', employee.id), ('sales_employee_id', '=', employee.id)]
    return ['&', '&', ('type', '=', 'opportunity'),
            '|', ('active', '=', True), ('won_status', '=', 'lost')] + who


def _status_domain(status):
    return {
        'won': [('active', '=', True), ('stage_id.is_won', '=', True)],
        'lost': [('active', '=', False)],
        'open': [('active', '=', True), ('stage_id.is_won', '=', False)],
    }[status]


def _lead_status(lead):
    if not lead.active:
        return 'lost'
    return 'won' if lead.stage_id.is_won else 'open'


def _find_lead(Lead, employee, lead_id):
    lead = Lead.search(_scope_domain(employee) + [('id', '=', int(lead_id))], limit=1)
    if not lead:
        return None, _response(False, 404, {'message': "Opportunity not found"})
    return lead, None


# ---------------------------------------------------------------------------
# response data
# ---------------------------------------------------------------------------
def _attachment_data(att, lead, employee=None):
    data = {
        'id': att.id,
        'name': att.name,
        'mimetype': att.mimetype,
        'size': att.file_size,
        'url': '/api/mech/crm/opportunity/%d/attachment/%d' % (lead.id, att.id),
    }
    if employee:
        # preview pop-up / full view (20.0.1.8.0)
        from .api_attachments import attachment_links      # late import: api_attachments imports this module
        data.update(attachment_links(att, employee))
    return data


def _local_dt(employee, dt):
    return _to_local(employee, dt) if dt else None


def _local_date(employee, dt):
    local = _local_dt(employee, dt)
    return local.date().isoformat() if local else None


def _app_stage(lead):
    key = lead.rfq_app_stage or 'submitted'
    label, color = APP_STAGES.get(key, (key, None))
    return key, label, color


def _opportunity_summary(lead, attachment_count=0, viewer=None):
    '''One item of the list.'''
    employee = lead.mech_submitted_by_id
    status = _lead_status(lead)
    app_stage, app_stage_label, app_stage_color = _app_stage(lead)
    viewer = viewer or employee
    return {
        'opportunity_id': lead.id,
        # names of the 7 Dec 2026 list: id, number, title, created_on, stage, stage_label
        'id': lead.id,
        'number': lead[RFQ_FIELD] or None,
        'title': lead.name,
        'created_on': _local_date(viewer, lead.create_date) if viewer else
        (lead.create_date.date().isoformat() if lead.create_date else None),
        'app_stage': app_stage,
        'app_stage_label': app_stage_label,
        'app_stage_color': app_stage_color,
        'extension_status': lead.rfq_extension_state or None,
        'rfq_sequence': lead[RFQ_FIELD] or None,
        'description': lead.name,
        'company_id': lead.company_id.id or None,
        'company_name': lead.company_id.name or None,
        'partner': {'id': lead.partner_id.id, 'name': lead.partner_id.name,
                    'displayName': lead.partner_id.display_name} if lead.partner_id else None,
        'customer_name': lead.partner_name or None,
        'contact_name': lead.contact_name or None,
        'phone': lead.phone or None,
        'email': lead.email_from or None,
        'stage': {'id': lead.stage_id.id, 'name': lead.stage_id.name} if lead.stage_id else None,
        'status': status,
        'isWon': status == 'won',
        'isLost': status == 'lost',
        'lostReason': (lead.lost_reason_id.name or lead.lost_reason_text or None) if status == 'lost' else None,
        'is_sale_confirmed': bool(lead.is_sale_confirmed),
        'rfq_deadline': lead.date_deadline.isoformat() if lead.date_deadline else None,
        'submitted_by': {
            'employee_id': employee.id,
            'employee_name': employee.name,
            'company_name': employee.company_id.name,
        } if employee else None,
        'attachmentCount': attachment_count,
        'createdAt': _iso(lead.create_date),
        'updatedAt': _iso(lead.write_date),
    }


def _user_team(user, company):
    emp = user.sudo().employee_ids.filtered(lambda e: e.company_id == company)[:1] or user.sudo().employee_ids[:1]
    return emp.department_id.name or None


def _rejection_data(lead, employee):
    if lead.rfq_approval_state != 'rejected' or not lead.active:
        return None
    by_name = lead.rfq_rejected_by_id.name or None
    team = lead.rfq_rejected_by_team or None
    on = _local_date(employee, lead.rfq_rejected_on)
    on_display = _local_dt(employee, lead.rfq_rejected_on).strftime('%d %b %Y') if lead.rfq_rejected_on else None
    who = '%s (%s)' % (by_name, team) if (by_name and team) else (by_name or '')
    return {
        'by_name': by_name,
        'by_team': team,
        'on': on,
        'at': _iso(lead.rfq_rejected_on),
        'reason': lead.rfq_rejection_reason or None,
        # banner: "Rejected by Priya Shankar (Sales) · 10 Nov 2026"
        'label': ' · '.join(p for p in ("Rejected by %s" % who if who else "Rejected", on_display) if p),
    }


def _lost_data(lead, employee):
    if lead.active:
        return None
    return {
        'reason': lead.lost_reason_id.name or lead.lost_reason_text or None,
        'on': _local_date(employee, lead.date_closed or lead.write_date),
    }


def _extension_data(lead, employee):
    state = lead.rfq_extension_state or None
    stage = lead.rfq_app_stage
    return {
        'status': state,                    # null, requested, approved, refused
        'requested_deadline': lead.rfq_extension_deadline.isoformat() if lead.rfq_extension_deadline else None,
        'current_deadline': lead.date_deadline.isoformat() if lead.date_deadline else None,
        'reason': lead.rfq_extension_reason or None,
        'requested_on': _local_date(employee, lead.rfq_extension_requested_on),
        'decided_on': _local_date(employee, lead.rfq_extension_decided_on),
        'refuse_reason': lead.rfq_extension_refuse_reason or None,
        'can_request': state != 'requested' and stage != 'sale_order',
    }


def _approval_data(lead, employee):
    approver = (lead.company_id or employee.company_id).sudo().rfq_approver_id
    return {
        'state': lead.rfq_approval_state,
        'approver': {'id': approver.id, 'name': approver.name,
                     'team': _user_team(approver, lead.company_id)} if approver else None,
        'approved_by': lead.rfq_approved_by_id.name or None,
        'approved_on': _local_date(employee, lead.rfq_approved_on),
        'submitted_on': _local_date(employee, lead.rfq_submitted_on or lead.create_date),
        'resubmit_count': lead.rfq_resubmit_count,
    }


def _opportunity_data(lead, employee):
    '''Full details (create, details and update responses).'''
    attachments = _lead_attachments(lead)
    data = _opportunity_summary(lead, len(attachments), viewer=employee)
    stage = lead.rfq_app_stage
    editable = _lead_status(lead) != 'won' and stage not in LOCKED_REASONS
    data.update({
        'remarks': (html2plaintext(lead.description).strip() or None) if lead.description else None,
        'canEdit': editable,
        'editable': editable,
        'locked_reason': None if editable else (LOCKED_REASONS.get(stage) or "This RFQ can't be changed"),
        'canResubmit': stage == 'rejected',
        'isMine': lead.mech_submitted_by_id == employee,
        'approval': _approval_data(lead, employee),
        'rejection': _rejection_data(lead, employee),
        'lost': _lost_data(lead, employee),
        'extension': _extension_data(lead, employee),
        'attachments': [_attachment_data(att, lead, employee) for att in attachments],
    })
    return data


# ---------------------------------------------------------------------------
# list filters (shared by the list and the tab counts, so the numbers always match the rows)
# ---------------------------------------------------------------------------
def _parse_month(employee, value):
    '''"2026-11" -> (first_day, utc_from, utc_to, None) in the employee's time zone, or an error.'''
    try:
        first = datetime.strptime(str(value).strip()[:7], '%Y-%m').date().replace(day=1)
    except ValueError:
        return None, None, None, _response(False, 400, {'message': "month must be in YYYY-MM format"})
    nxt = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    utc_from = _to_utc(employee, datetime.combine(first, datetime.min.time()))
    utc_to = _to_utc(employee, datetime.combine(nxt, datetime.min.time()))
    return first, utc_from, utc_to, None


def _list_domain(Lead, employee, kw, with_stage=True):
    '''
    Domain of the CRM list from the query string:
      q, mine, company_id, stage_id (pipeline stage), status (open / won / lost),
      month (YYYY-MM, creation month in the employee's time zone) and
      stage (app stage tab: submitted, approved, rejected, lost, quoted, sale_order).
    Returns (domain, info, None) or (None, None, error_response).
    '''
    term = _search_term(kw)
    mine = _to_bool(kw.get('mine'))
    company_id = str(kw.get('company_id') or kw.get('companyId') or '').strip()
    stage_id = str(kw.get('stage_id') or kw.get('stageId') or '').strip()
    status = str(kw.get('status') or '').strip().lower()
    app_stage = str(kw.get('stage') or kw.get('app_stage') or kw.get('appStage') or '').strip().lower()
    month = str(kw.get('month') or '').strip()
    if status and status not in STATUS_VALUES:
        return None, None, _response(False, 400, {'message': "status must be one of: %s" % ', '.join(STATUS_VALUES)})
    if company_id and not company_id.isdigit():
        return None, None, _response(False, 400, {'message': "company_id must be a number"})
    if stage_id and not stage_id.isdigit():
        return None, None, _response(False, 400, {'message': "stage_id must be a number"})
    if with_stage and app_stage and app_stage not in APP_STAGES:
        return None, None, _response(False, 400, {'message': "stage must be one of: %s" % ', '.join(APP_STAGES)})

    domain = _scope_domain(employee)
    info = {}
    if mine:
        domain.append(('mech_submitted_by_id', '=', employee.id))
    if company_id:
        domain.append(('company_id', '=', int(company_id)))
    if stage_id:
        domain.append(('stage_id', '=', int(stage_id)))
    if status:
        domain += _status_domain(status)
        info['status'] = status
    if month:
        first, utc_from, utc_to, error = _parse_month(employee, month)
        if error:
            return None, None, error
        domain += [('create_date', '>=', utc_from), ('create_date', '<', utc_to)]
        info['month'] = first.strftime('%Y-%m')
        info['monthLabel'] = first.strftime('%B %Y')
    if with_stage and app_stage:
        domain.append(('rfq_app_stage', '=', app_stage))
        info['stage'] = app_stage
    if term:
        fields_ = [RFQ_FIELD, 'name', 'contact_name', 'email_from', 'phone', 'partner_name',
                   'partner_id.complete_name']
        fields_ = [f for f in fields_ if f.split('.')[0] in Lead._fields]
        domain += ['|'] * (len(fields_) - 1) + [(f, 'ilike', term) for f in fields_]
        info['search'] = term
    return domain, info, None


def _stage_tabs(counts):
    return [{'key': key, 'label': label, 'color': color, 'count': counts.get(key, 0)}
            for key, (label, color) in APP_STAGES.items()]


# ---------------------------------------------------------------------------
# update (shared by update and resubmit)
# ---------------------------------------------------------------------------
def _apply_update(lead, employee, body, kw, require_change=True):
    '''
    Check and save the fields that were sent (same rules as create), log old -> new in the chatter.
    Returns ({"fields": [...], "changed": bool, "revived": bool}, None) or (None, error_response).
    '''
    values, error = _read_fields(body, kw)
    if error:
        return None, error

    # the company decides the RFQ number, so it can't be moved afterwards
    sent, company_id = _present(body, kw, ('company_id', 'companyId'))
    if sent and company_id and company_id != str(lead.company_id.id):
        return None, _response(False, 400, {'message': "The company of an opportunity can't be changed"})

    sent, partner, error = _read_partner(body, kw, lead.company_id)
    if error:
        return None, error
    partner_changed = sent and partner != lead.partner_id

    sent, deadline, error = _read_deadline(body, kw)
    if error:
        return None, error
    deadline_changed = sent and deadline != lead.date_deadline

    current = {
        'description': lead.name or '',
        'contact_name': lead.contact_name or '',
        'phone': lead.phone or '',
        'email': lead.email_from or '',
        'remarks': html2plaintext(lead.description).strip() if lead.description else '',
    }
    before = dict(current)
    if partner_changed:
        # Odoo copies the new contact's name, phone and email (when it has them)
        current.update({k: v for k, v in _partner_defaults(partner).items() if v})
    changed = {k: v for k, v in values.items() if v != current[k]}
    error = _check_required({**current, **changed}, partner if partner_changed else lead.partner_id)
    if error:
        return None, error

    remove_ids, error = _id_list(body, kw, 'remove_attachment_ids', 'removeAttachmentIds')
    if error:
        return None, error
    to_remove = request.env['ir.attachment'].sudo()
    if remove_ids:
        to_remove = to_remove.search(_attachment_domain([lead.id]) + [('id', 'in', remove_ids)])
        if len(to_remove) != len(remove_ids):
            return None, _response(False, 404, {'message': "Attachment not found on this opportunity"})

    files, error = _read_attachments(body)
    if error:
        return None, error
    if not changed and not partner_changed and not deadline_changed and not files and not to_remove:
        if require_change:
            return None, _response(False, 400, {'message': "Nothing to update"})
        return {'fields': [], 'changed': False, 'revived': False}, None

    # ---- save -------------------------------------------------------------
    old_partner = lead.partner_id
    old_deadline = lead.date_deadline
    was_lost = not lead.active

    vals = _lead_vals(changed)
    final = {**current, **changed}
    if partner_changed:
        vals['partner_id'] = partner.id or False
        for key, field in (('contact_name', 'contact_name'), ('phone', 'phone'), ('email', 'email_from')):
            vals.setdefault(field, final.get(key) or False)
    if deadline_changed:
        vals['date_deadline'] = deadline
    if vals:
        # every change is logged below with its old and new value, in one note
        lead.with_context(mail_notrack=True).write(vals)
    removed_names = to_remove.mapped('name')
    to_remove.unlink()
    attachments = _save_attachments(lead, files)

    # ---- chatter: old -> new ----------------------------------------------
    changes = []
    for key, label in (('description', "Description"), ('contact_name', "Contact Person"),
                       ('phone', "Phone"), ('email', "Email"), ('remarks', "Remarks")):
        if final[key] != before[key]:
            changes.append((label, before[key], final[key]))
    if partner_changed:
        changes.append(("Contact", old_partner.display_name or '', partner.display_name or ''))
    if deadline_changed:
        changes.append(("RFQ Deadline", format_date(lead.env, old_deadline) if old_deadline else '',
                        format_date(lead.env, deadline)))
    if attachments:
        changes.append(("Files Added", '', ', '.join(attachments.mapped('name'))))
    if removed_names:
        changes.append(("Files Removed", ', '.join(removed_names), ''))

    empty = Markup('<i>%s</i>') % "(empty)"
    note = Markup("Updated from the mobile app by <b>%s</b>") % employee.name
    note += Markup('<ul class="mb-0">%s</ul>') % Markup('').join(
        Markup('<li>%s: %s &#8594; %s</li>') % (label, old or empty, new or empty)
        for label, old, new in changes)
    lead.message_post(body=note, attachment_ids=attachments.ids, subtype_xmlid='mail.mt_note')

    # ---- a new deadline revives a lost opportunity ---------------------------
    revived = False
    if was_lost and deadline_changed:
        revived = bool(lead._paseo_revive_opportunity(
            message=Markup("RFQ deadline changed to <b>%s</b> from the mobile app by <b>%s</b>. "
                           "Moved back to the Qualified stage.") % (format_date(lead.env, deadline),
                                                                     employee.name)))

    fields_changed = sorted(changed) + (['partner'] if partner_changed else []) \
        + (['rfq_deadline'] if deadline_changed else [])
    _logger.info("Opportunity updated from app: %s (id %s) by %s (employee id %s): fields %s, "
                 "+%d / -%d file(s)%s", lead[RFQ_FIELD], lead.id, employee.name, employee.id,
                 fields_changed, len(attachments), len(removed_names), ", revived" if revived else "")
    return {'fields': fields_changed, 'changed': True, 'revived': revived}, None


def _rfq_label(lead):
    return ("RFQ %s" % lead[RFQ_FIELD]) if lead[RFQ_FIELD] else "Opportunity"


# ---------------------------------------------------------------------------
# controller
# ---------------------------------------------------------------------------
class MechCrmAPI(http.Controller):

    # ------------------------------------------------------------------
    # 14. Create
    # ------------------------------------------------------------------
    @http.route('/api/mech/crm/opportunity', type='http', auth='public', methods=['POST'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def create_opportunity(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error

        body = _request_body()
        values, error = _read_fields(body, kw)
        if error:
            return error
        values = {k: v for k, v in values.items() if v}      # empty = not given on create

        company = employee.company_id
        sent, company_id = _present(body, kw, ('company_id', 'companyId'))
        if sent and company_id:
            if not company_id.isdigit():
                return _response(False, 400, {'message': "Please select a valid company"})
            company = request.env['res.company'].sudo().browse(int(company_id)).exists()
            if not company or not company.active:
                return _response(False, 404, {'message': "Company not found"})
        if company not in record.user_id.company_ids:
            return _response(False, 403, {'message': "Opportunities can't be created for this company "
                                                     "from the app. Please contact your admin"})

        # Contact person: a contact picked from /api/mech/contacts (partner_id), or typed in.
        # Fields not sent are filled from the contact by Odoo, as in the Odoo form.
        sent, partner, error = _read_partner(body, kw, company)
        if error:
            return error
        if not partner:
            # no contact picked: a new contact is created from the typed name and phone
            error = _check_new_contact(values)
            if error:
                return error
        defaults = _partner_defaults(partner)
        error = _check_required({k: values.get(k) or defaults.get(k) for k in FIELD_NAMES}, partner)
        if error:
            return error

        files, error = _read_attachments(body)
        if error:
            return error
        Lead, error = _leads()
        if error:
            return error

        new_partner = not partner
        if new_partner:
            partner = _create_partner(values, company)

        lead = Lead.with_company(company).create({
            **_lead_vals(values),
            'partner_id': partner.id or False,
            'type': 'opportunity',
            'company_id': company.id,
            # The API user is shared by all employees; don't make it the salesperson.
            'user_id': employee.user_id.id or False,
            'mech_submitted_by_id': employee.id,
            'rfq_approval_state': 'submitted',          # app tab "Submitted" until the approver decides
        })
        attachments = _save_attachments(lead, files)
        note = Markup("Submitted from the mobile app by <b>%s</b>") % employee.name
        if new_partner:
            note += Markup("<br/>New contact created: <b>%s</b>") % partner.display_name
        lead.message_post(body=note, attachment_ids=attachments.ids, subtype_xmlid='mail.mt_note')
        # waits for the RFQ approver (app tab "Submitted"); the approver gets a to-do
        lead._paseo_rfq_request_approval(note=_("Submitted from the mobile app by %s") % employee.name)

        if not lead[RFQ_FIELD]:
            _logger.warning("Opportunity %s created without an %s", lead.id, RFQ_FIELD)
        _logger.info("Opportunity from app: %s (id %s, %s) by %s (employee id %s), %d file(s)%s",
                     lead[RFQ_FIELD], lead.id, company.name, employee.name, employee.id, len(attachments),
                     ", new contact %s" % partner.id if new_partner else "")

        return _response(True, 200, {
            'message': ("RFQ %s created successfully" % lead[RFQ_FIELD]) if lead[RFQ_FIELD]
                       else "Opportunity created successfully",
            **_opportunity_data(lead, employee),
        })

    # ------------------------------------------------------------------
    # 15. List / search, with pagination
    #     New in 20.0.1.8.0: ?stage= (app stage tab) and ?month=YYYY-MM
    # ------------------------------------------------------------------
    @http.route('/api/mech/crm/opportunities', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def opportunity_list(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        page, limit, offset, error = _pagination(kw)
        if error:
            return error
        Lead, error = _leads()
        if error:
            return error
        domain, info, error = _list_domain(Lead, employee, kw)
        if error:
            return error

        total = Lead.search_count(domain)
        leads = Lead.search(domain, offset=offset, limit=limit, order='create_date desc, id desc')
        counts = Counter(request.env['ir.attachment'].sudo().search(
            _attachment_domain(leads.ids)).mapped('res_id'))

        data = {
            'opportunities': [_opportunity_summary(lead, counts.get(lead.id, 0), viewer=employee)
                              for lead in leads],
            'count': len(leads),
            'pagination': _page_info(page, limit, total),
        }
        data.update(info)
        return _response(True, 200, data)

    # ------------------------------------------------------------------
    # 15b. Tab counts (Submitted, Approved, Rejected, Lost, Quoted, Sale order) - 20.0.1.8.0
    #      Same filters as the list (month, q, mine, company_id, ...), without "stage".
    # ------------------------------------------------------------------
    @http.route(['/api/mech/crm/opportunities/stage-counts', '/api/mech/crm/stage-counts'], type='http',
                auth='public', methods=['GET'], csrf=False, cors='*', save_session=False)
    @_json_api
    def opportunity_stage_counts(self, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        Lead, error = _leads()
        if error:
            return error
        domain, info, error = _list_domain(Lead, employee, kw, with_stage=False)
        if error:
            return error
        counts = {stage: count for stage, count in Lead._read_group(domain, ['rfq_app_stage'], ['__count'])}
        data = {
            'message': "Stage counts fetched successfully",
            # flat numbers: submitted, approved, rejected, lost, quoted, sale_order
            **{key: counts.get(key, 0) for key in APP_STAGES},
            'total': sum(counts.get(key, 0) for key in APP_STAGES),
            'tabs': _stage_tabs(counts),
            'header': {'title': "CRM", 'employeeName': employee.name},
        }
        if info.get('month'):
            first = datetime.strptime(info['month'], '%Y-%m').date()
            data['previousMonth'] = (first - timedelta(days=1)).strftime('%Y-%m')
            data['nextMonth'] = (first.replace(day=28) + timedelta(days=4)).strftime('%Y-%m')
        data.update(info)
        return _response(True, 200, data)

    # ------------------------------------------------------------------
    # 16. Details (for the edit screen and the Rejected / Lost details)
    # ------------------------------------------------------------------
    @http.route('/api/mech/crm/opportunity/<int:opportunity_id>', type='http', auth='public',
                methods=['GET'], csrf=False, cors='*', save_session=False)
    @_json_api
    def opportunity_detail(self, opportunity_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        Lead, error = _leads()
        if error:
            return error
        lead, error = _find_lead(Lead, employee, opportunity_id)
        if error:
            return error
        return _response(True, 200, {
            'message': "Opportunity details fetched successfully",
            **_opportunity_data(lead, employee),
        })

    # ------------------------------------------------------------------
    # 17. Update (only the fields that are sent are changed)
    #     An approved RFQ goes back to "submitted" (re-approval).
    #     "resubmit": true on a rejected RFQ = Edit & resubmit (same as 17b).
    # ------------------------------------------------------------------
    @http.route('/api/mech/crm/opportunity/<int:opportunity_id>/update', type='http', auth='public',
                methods=['POST', 'PATCH', 'PUT'], csrf=False, cors='*', save_session=False)
    @_json_api
    def opportunity_update(self, opportunity_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        Lead, error = _leads()
        if error:
            return error
        lead, error = _find_lead(Lead, employee, opportunity_id)
        if error:
            return error
        if _lead_status(lead) == 'won':
            return _response(False, 409, {'message': "This opportunity is already won and can't be changed"})
        stage = lead.rfq_app_stage
        if stage in ('quoted', 'sale_order'):
            return _response(False, 409, {'message': LOCKED_REASONS[stage], 'locked_reason': LOCKED_REASONS[stage]})

        body = _request_body()
        resubmit = _to_bool(_input(body, kw, 'resubmit'))
        if resubmit and (stage != 'rejected' or lead.rfq_approval_state != 'rejected'):
            return _response(False, 409, {'message': "Only a rejected RFQ can be resubmitted"})
        was_approved = stage == 'approved'

        result, error = _apply_update(lead, employee, body, kw, require_change=not resubmit)
        if error:
            return error

        reapproval = False
        if was_approved and result['changed'] and lead.active:
            lead._paseo_rfq_back_to_submitted(by_name=employee.name)
            reapproval = True
        if resubmit:
            lead._paseo_rfq_resubmit(by_name=employee.name)

        label = _rfq_label(lead)
        message = "%s updated successfully" % label
        if result['revived']:
            message = "%s updated and moved back to Qualified" % label
        if reapproval:
            message = "%s updated and sent for approval again" % label
        if resubmit:
            message = "%s resubmitted for approval" % label
        return _response(True, 200, {
            'message': message,
            'revived': result['revived'],
            'reapproval': reapproval,
            'resubmitted': resubmit,
            **_opportunity_data(lead, employee),
        })

    # ------------------------------------------------------------------
    # 17b. Rejected > Edit & resubmit - 20.0.1.8.0
    #      Body: the edited fields (optional, same as update). rejected -> submitted,
    #      the rejection is cleared (kept in the chatter) and the approver gets a to-do.
    # ------------------------------------------------------------------
    @http.route('/api/mech/crm/opportunity/<int:opportunity_id>/resubmit', type='http', auth='public',
                methods=['POST'], csrf=False, cors='*', save_session=False)
    @_json_api
    def opportunity_resubmit(self, opportunity_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        Lead, error = _leads()
        if error:
            return error
        lead, error = _find_lead(Lead, employee, opportunity_id)
        if error:
            return error
        if not lead.active or lead.rfq_approval_state != 'rejected':
            return _response(False, 409, {'message': "Only a rejected RFQ can be resubmitted",
                                          'app_stage': lead.rfq_app_stage})

        result, error = _apply_update(lead, employee, _request_body(), kw, require_change=False)
        if error:
            return error
        lead._paseo_rfq_resubmit(by_name=employee.name)
        _logger.info("RFQ resubmitted from app: %s (id %s) by %s (employee id %s)",
                     lead[RFQ_FIELD], lead.id, employee.name, employee.id)
        return _response(True, 200, {
            'message': "%s resubmitted for approval" % _rfq_label(lead),
            'resubmitted': True,
            'changedFields': result['fields'],
            **_opportunity_data(lead, employee),
        })

    # ------------------------------------------------------------------
    # 17c. Lost / details > Extend deadline - 20.0.1.8.0
    #      {"new_deadline": "2026-12-15", "reason": "Customer asked for two more weeks"}
    #      The RFQ approver approves it in Odoo (a lost RFQ is then reopened) or refuses it.
    # ------------------------------------------------------------------
    @http.route('/api/mech/crm/opportunity/<int:opportunity_id>/deadline-extension', type='http',
                auth='public', methods=['POST'], csrf=False, cors='*', save_session=False)
    @_json_api
    def opportunity_deadline_extension(self, opportunity_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        Lead, error = _leads()
        if error:
            return error
        lead, error = _find_lead(Lead, employee, opportunity_id)
        if error:
            return error
        if lead.rfq_app_stage == 'sale_order' or _lead_status(lead) == 'won':
            return _response(False, 409, {'message': LOCKED_REASONS['sale_order']})
        if lead.rfq_extension_state == 'requested':
            return _response(False, 409, {
                'message': "A deadline extension is already waiting for approval",
                'extension': _extension_data(lead, employee),
            })

        body = _request_body()
        sent, value = _present(body, kw, NEW_DEADLINE_NAMES)
        if not sent or not value:
            return _response(False, 400, {'message': "Please select the new deadline"})
        try:
            new_deadline = date.fromisoformat(value[:10])
        except ValueError:
            return _response(False, 400, {'message': "new_deadline must be in YYYY-MM-DD format"})
        today = _local_today(employee)
        if lead.date_deadline and new_deadline <= lead.date_deadline:
            return _response(False, 400, {'message': "The new deadline must be after the current deadline (%s)"
                                                     % lead.date_deadline.isoformat()})
        if new_deadline < today:
            return _response(False, 400, {'message': "The new deadline can't be in the past"})
        sent, reason = _present(body, kw, ('reason', 'note', 'remarks'))
        if not reason:
            return _response(False, 400, {'message': "Please enter the reason"})
        if len(reason) > EXTENSION_REASON_MAX_LENGTH:
            return _response(False, 400, {'message': "Reason can be at most %d characters"
                                                     % EXTENSION_REASON_MAX_LENGTH})

        lead._paseo_rfq_request_extension(new_deadline, reason, employee)
        _logger.info("Deadline extension requested from app: %s (id %s) to %s by %s (employee id %s)",
                     lead[RFQ_FIELD], lead.id, new_deadline, employee.name, employee.id)
        return _response(True, 200, {
            'message': "Your deadline extension request has been sent for approval",
            **_opportunity_data(lead, employee),
        })

    # ------------------------------------------------------------------
    # 18. Open / download one attachment
    # ------------------------------------------------------------------
    @http.route('/api/mech/crm/opportunity/<int:opportunity_id>/attachment/<int:attachment_id>',
                type='http', auth='public', methods=['GET'], csrf=False, cors='*', save_session=False)
    @_json_api
    def opportunity_attachment(self, opportunity_id, attachment_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        Lead, error = _leads()
        if error:
            return error
        lead, error = _find_lead(Lead, employee, opportunity_id)
        if error:
            return error
        attachment = request.env['ir.attachment'].sudo().search(
            _attachment_domain([lead.id]) + [('id', '=', attachment_id)], limit=1)
        if not attachment:
            return _response(False, 404, {'message': "Attachment not found on this opportunity"})

        stream = request.env['ir.binary']._get_stream_from(attachment)
        return stream.get_response(as_attachment=_to_bool(kw.get('download')))

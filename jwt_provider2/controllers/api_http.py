# -*- coding: utf-8 -*-
from sqlite3 import DatabaseError
import werkzeug
from odoo import http, fields as odoo_fields
from odoo.http import request
from odoo.addons.auth_signup.models.res_partner import SignupError
from ..JwtRequest import jwt_request
from ..util import is_valid_email
from odoo.tools import DEFAULT_SERVER_DATETIME_FORMAT
import datetime
from datetime import timedelta, date
import jwt, requests, json
import logging
import random
import math
import ast
import re   
from odoo.exceptions import ValidationError
_logger = logging.getLogger(__name__)

_logger.warning("---------------------------------------MECH API CONTROLLER LOADED")

SENSITIVE_FIELDS = ['password', 'password_crypt', 'new_password', 'create_uid', 'write_uid']
SECRET_KEY = "6+8RpZ7ccvF1mPnCV4MDL7/ROLEIBp4f3hqRhvOeTx4="

def _json(payload, status=200):
    return request.make_response(
        json.dumps(payload),
        headers=[('Content-Type', 'application/json')],
        status=status,
    )
    
from functools import wraps

def _json(payload, status=200):
    return request.make_response(
        json.dumps(payload),
        headers=[('Content-Type', 'application/json')],
        status=status,
    )


def _response(success, status_code, data):
    return request.make_json_response(
        {'success': success, 'statusCode': status_code, 'data': data},
        status=status_code,
    )

def json_errors(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        result = func(*args, **kwargs)
        if isinstance(result, dict):
            status = result.get('code') or 500
            return _json({
                'success': False,
                'error': {
                    'code': 'UNAUTHORIZED' if status == 401 else 'ERROR',
                    'message': result.get('message'),
                },
            }, status)
        return result
    return wrapper


# ===========================================================================
# Organizations (res.company) - shared helpers for GET / POST / PATCH
# ===========================================================================
from odoo.exceptions import AccessError, UserError
try:
    from psycopg2 import IntegrityError
except ImportError:  # pragma: no cover
    IntegrityError = None

# Standard 15-character Indian GSTIN, e.g. 33AAAAA0000A1Z5
GSTIN_RE = re.compile(r'^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$')

# Fields a client may send on POST / PATCH
ORG_WRITABLE_FIELDS = {
    'code', 'legalName', 'gstin', 'stateCode',
    'registeredAddress', 'isActive', 'parentId',
}
# Fields returned by GET that are computed -> silently ignored if sent back
ORG_READONLY_FIELDS = {'id', 'isConfigured', 'isParent', 'isChild'}
# registeredAddress key -> res.company field
ORG_ADDRESS_MAP = {
    'line1': 'street',
    'line2': 'street2',
    'city': 'city',
    'postalCode': 'zip',
}


class ApiError(Exception):
    '''Raised inside organization handlers, turned into a JSON error response.'''

    def __init__(self, status, code, message, details=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details


def _error(status, code, message, details=None):
    error = {'code': code, 'message': message}
    if details:
        error['details'] = details
    return _json({'success': False, 'error': error}, status)


def _serialize_organization(c):
    '''Single source of truth for the organization JSON shape (GET/POST/PATCH).'''
    p = c.partner_id
    gstin = p.vat or None
    address = None
    if p.street and p.city and p.zip:
        address = {
            'line1': p.street,
            'line2': p.street2 or None,
            'city': p.city,
            'postalCode': p.zip,
        }
    code = c.short_code if 'short_code' in c._fields else None
    state_code = None
    if p.state_id and 'l10n_in_tin' in p.state_id._fields:
        state_code = p.state_id.l10n_in_tin or None
    return {
        'id': str(c.id),
        'code': code or str(c.id),
        'legalName': c.name,
        'gstin': c.vat,
        'stateCode': state_code,
        'registeredAddress': address,
        'isConfigured': bool(gstin),
        'isActive': bool(c.active),
        # hierarchy
        'isParent': bool(c.child_ids),   # has at least one child company
        'isChild': bool(c.parent_id),    # belongs to a parent company
        'parentId': str(c.parent_id.id) if c.parent_id else None,
    }


def _token_user():
    '''
    Return the res.users record that owns the Bearer token of THIS request.

    The jwt middleware has already validated the token; we re-read it from the
    request headers (instead of the shared jwt_request.token) so concurrent
    requests can never mix users up.
    '''
    header = request.httprequest.headers.get('Authorization') or ''
    parts = header.split(' ', 1)
    token = parts[1].strip() if len(parts) == 2 else ''
    user = jwt_request.verify(token) if token else False
    if not user:
        raise ApiError(401, 'UNAUTHORIZED', 'Invalid token')
    return user


def _read_json_body():
    raw = request.httprequest.get_data(as_text=True) or ''
    if not raw.strip():
        raise ApiError(400, 'INVALID_BODY', 'Request body must be a JSON object')
    try:
        body = json.loads(raw)
    except ValueError:
        raise ApiError(400, 'INVALID_JSON', 'Request body is not valid JSON')
    if not isinstance(body, dict):
        raise ApiError(400, 'INVALID_BODY', 'Request body must be a JSON object')
    return body


def _clean(value):
    '''Strip strings; turn empty strings into None.'''
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def _build_company_vals(body, company=None):
    '''
    Validate the API payload and convert it to res.company values.

    `company` is None for POST (create: legalName required, address needs
    line1/city/postalCode) and the existing record for PATCH (every field
    optional, only the keys present in the body are written, null clears).
    '''
    is_update = company is not None
    Company = request.env['res.company'].sudo()
    State = request.env['res.country.state'].sudo()
    has_tin = 'l10n_in_tin' in State._fields
    errors = {}
    vals = {}

    unknown = set(body) - ORG_WRITABLE_FIELDS - ORG_READONLY_FIELDS
    if unknown:
        errors['_unknown'] = 'Unknown field(s): %s' % ', '.join(sorted(unknown))
    if is_update and not (set(body) & ORG_WRITABLE_FIELDS):
        raise ApiError(400, 'VALIDATION_ERROR',
                       'Provide at least one of: %s' % ', '.join(sorted(ORG_WRITABLE_FIELDS)))

    # --- legalName -> name (required on create, cannot be blanked) ---------
    if 'legalName' in body or not is_update:
        name = _clean(body.get('legalName'))
        if not isinstance(name, str):
            errors['legalName'] = 'Required, must be a non-empty string'
        else:
            vals['name'] = name

    # --- code -> short_code -------------------------------------------------
    code_required = 'short_code' in Company._fields and Company._fields['short_code'].required
    if 'code' not in body and code_required and not is_update:
        errors['code'] = 'Required, must be a non-empty string'
    if 'code' in body:
        code = _clean(body['code'])
        if 'short_code' not in Company._fields:
            errors['code'] = 'Not supported: res.company has no short_code field'
        elif code is None and code_required:
            errors['code'] = 'Required, must be a non-empty string'
        elif code is None:
            vals['short_code'] = False
        elif isinstance(code, str):
            vals['short_code'] = code
        else:
            errors['code'] = 'Must be a string or null'

    # --- gstin -> vat -------------------------------------------------------
    if 'gstin' in body:
        gstin = _clean(body['gstin'])
        if gstin is None:
            vals['vat'] = False
        elif not isinstance(gstin, str):
            errors['gstin'] = 'Must be a string or null'
        else:
            gstin = gstin.upper()
            if not GSTIN_RE.match(gstin):
                errors['gstin'] = 'Invalid GSTIN format (expected 15 characters, e.g. 33AAAAA0000A1Z5)'
            else:
                vals['vat'] = gstin

    # --- stateCode -> state_id (+ country_id) --------------------------------
    state = State
    if 'stateCode' in body:
        sc = _clean(body['stateCode'])
        if sc is None:
            vals['state_id'] = False
        elif isinstance(sc, bool) or not isinstance(sc, (str, int)):
            errors['stateCode'] = 'Must be a string such as "33", or null'
        elif not has_tin:
            errors['stateCode'] = 'Not supported: Indian localization (l10n_in) is not installed'
        else:
            sc = str(sc).zfill(2)
            state = State.search([('l10n_in_tin', '=', sc), ('country_id.code', '=', 'IN')], limit=1)
            if not state:
                errors['stateCode'] = 'Unknown state code %r' % sc
            else:
                vals['state_id'] = state.id
                vals['country_id'] = state.country_id.id

    # --- GSTIN prefix must match the state code -----------------------------
    if ('vat' in vals or 'state_id' in vals) and 'gstin' not in errors and 'stateCode' not in errors:
        eff_gstin = vals['vat'] if 'vat' in vals else (company.vat if is_update else False)
        if 'state_id' in vals:
            eff_state = state if vals['state_id'] else State
        else:
            eff_state = company.partner_id.state_id if is_update else State
        eff_tin = eff_state.l10n_in_tin if (eff_state and has_tin) else None
        if eff_gstin and eff_tin and GSTIN_RE.match(eff_gstin) and eff_gstin[:2] != eff_tin:
            errors['gstin'] = 'GSTIN state prefix %s does not match stateCode %s' % (eff_gstin[:2], eff_tin)

    # --- registeredAddress -> street / street2 / city / zip ------------------
    if 'registeredAddress' in body:
        addr = body['registeredAddress']
        if addr is None:
            vals.update({f: False for f in ORG_ADDRESS_MAP.values()})
        elif not isinstance(addr, dict):
            errors['registeredAddress'] = 'Must be an object or null'
        else:
            unknown_addr = set(addr) - set(ORG_ADDRESS_MAP)
            if unknown_addr:
                errors['registeredAddress'] = 'Unknown field(s): %s' % ', '.join(sorted(unknown_addr))
            required = set() if is_update else {'line1', 'city', 'postalCode'}
            for key, field_name in ORG_ADDRESS_MAP.items():
                if key not in addr and key not in required:
                    continue
                value = _clean(addr.get(key))
                if key == 'postalCode' and isinstance(value, int) and not isinstance(value, bool):
                    value = str(value)
                if value is None:
                    if key in required:
                        errors['registeredAddress.%s' % key] = 'Required'
                    else:
                        vals[field_name] = False
                elif isinstance(value, str):
                    vals[field_name] = value
                else:
                    errors['registeredAddress.%s' % key] = 'Must be a string or null'

    # --- isActive -> active ---------------------------------------------------
    if 'isActive' in body:
        if not isinstance(body['isActive'], bool):
            errors['isActive'] = 'Must be true or false'
        else:
            vals['active'] = body['isActive']

    # --- parentId -> parent_id -------------------------------------------------
    if 'parentId' in body:
        pid = _clean(body['parentId'])
        if pid is None:
            vals['parent_id'] = False
        else:
            try:
                if isinstance(pid, bool):
                    raise ValueError
                pid = int(pid)
            except (TypeError, ValueError):
                errors['parentId'] = 'Must be an organization id or null'
            else:
                parent = Company.with_context(active_test=False).browse(pid).exists()
                if not parent:
                    errors['parentId'] = 'Organization %s not found' % pid
                elif is_update and parent.id == company.id:
                    errors['parentId'] = 'An organization cannot be its own parent'
                else:
                    vals['parent_id'] = parent.id
        # Unchanged parent (client echoed the GET payload): don't write it,
        # Odoo refuses any write on parent_id of an existing company.
        if is_update and 'parent_id' in vals and vals['parent_id'] == (company.parent_id.id or False):
            vals.pop('parent_id')

    if errors:
        raise ApiError(400, 'VALIDATION_ERROR', 'Invalid request body', errors)
    return vals


def _check_org_conflicts(vals, company=None):
    '''409 if name / code / GSTIN is already used by another organization.'''
    Company = request.env['res.company'].sudo().with_context(active_test=False)
    exclude = [('id', '!=', company.id)] if company else []
    conflicts = {}
    for field_name, api_key in (('name', 'legalName'), ('short_code', 'code'), ('vat', 'gstin')):
        value = vals.get(field_name)
        if value and field_name in Company._fields:
            if Company.search([(field_name, '=', value)] + exclude, limit=1):
                conflicts[api_key] = 'Another organization already uses %r' % value
    if conflicts:
        raise ApiError(409, 'CONFLICT', 'Organization already exists', conflicts)


def _org_error_response(e, where):
    if isinstance(e, ApiError):
        return _error(e.status, e.code, e.message, e.details)
    if isinstance(e, AccessError):  # must come before UserError (subclass)
        return _error(403, 'FORBIDDEN', str(e))
    if isinstance(e, (ValidationError, UserError)):
        return _error(400, 'VALIDATION_ERROR', str(e))
    if IntegrityError is not None and isinstance(e, IntegrityError):
        return _error(409, 'CONFLICT', 'The data violates a database constraint')
    _logger.exception("%s failed", where)
    return _error(500, 'SERVER_ERROR', str(e))


# ===========================================================================
# Locations - served from Odoo's stock.location
# Standard fields used as-is: id, company_id, name, complete_name, usage,
# location_id (parent), barcode, active, scrap/return/replenish flags and
# warehouse_id. Extra fields (address, capabilities, order alerts, stock
# ownership, version) come from the fivetwo_aassi_connector module; safe
# defaults are used if it is not installed.
# ===========================================================================
def _val(rec, field_name, default):
    return rec[field_name] if field_name in rec._fields else default


def _serialize_location(loc):
    '''JSON shape of one location (stock.location) for /api/v1/locations.'''
    p = _val(loc, 'address_partner_id', False)
    address = None
    if p and (p.street or p.street2 or p.city or p.zip or p.state_id):
        state = p.state_id
        address = {
            'line1': p.street or None,
            'line2': p.street2 or None,
            'city': p.city or None,
            'stateCode': (state.l10n_in_tin or None) if (state and 'l10n_in_tin' in state._fields) else None,
            'postalCode': p.zip or None,
        }
    parent = loc.location_id
    wh = _val(loc, 'warehouse_id', False)
    return {
        'id': str(loc.id),
        'organizationId': str(loc.company_id.id) if loc.company_id else None,
        'name': loc.name,
        'completeName': _val(loc, 'complete_name', None) or loc.name,
        'barcode': _val(loc, 'barcode', False) or None,
        'usage': loc.usage,
        'parentId': str(parent.id) if parent else None,
        'warehouseId': str(wh.id) if wh else None,
        'address': address,
        'contactPhone': (p.phone or None) if p else None,
        'isScrapLocation': bool(_val(loc, 'scrap_location', False)),
        'isReturnLocation': bool(_val(loc, 'return_location', False)),
        'isReplenishLocation': bool(_val(loc, 'replenish_location', False)),
        'capabilities': {
            'canHoldStock': bool(_val(loc, 'can_hold_stock', True)),
            'canFulfilOrders': bool(_val(loc, 'can_fulfil_orders', False)),
            'canAcceptReturns': bool(_val(loc, 'can_accept_returns', False)),
            'isPickupPoint': bool(_val(loc, 'is_pickup_point', False)),
            'isSalesChannel': bool(_val(loc, 'is_sales_channel', False)),
        },
        'orderAlerts': {
            'emailOn': bool(_val(loc, 'order_alert_email_on', False)),
            'email': _val(loc, 'order_alert_email', False) or None,
            'smsOn': bool(_val(loc, 'order_alert_sms_on', False)),
            'mobile': _val(loc, 'order_alert_mobile', False) or None,
        },
        'stockOwnership': _val(loc, 'stock_ownership', 'own') or 'own',
        'isActive': bool(loc.active),
        'version': _val(loc, 'api_version', 1) or 1,
    }


LOC_WRITABLE_FIELDS = {
    'organizationId', 'parentId', 'name', 'barcode', 'usage', 'address', 'contactPhone',
    'isScrapLocation', 'isReturnLocation', 'isReplenishLocation',
    'capabilities', 'orderAlerts', 'stockOwnership', 'isActive',
}
LOC_READONLY_FIELDS = {'id', 'completeName', 'warehouseId', 'version'}
LOC_ADDRESS_MAP = {'line1': 'street', 'line2': 'street2', 'city': 'city', 'postalCode': 'zip'}
LOC_ADDRESS_REQUIRED = ('line1', 'city', 'postalCode')
LOC_FLAG_MAP = {
    'isScrapLocation': 'scrap_location',
    'isReturnLocation': 'return_location',
    'isReplenishLocation': 'replenish_location',
}
LOC_CAPABILITY_MAP = {
    'canHoldStock': 'can_hold_stock',
    'canFulfilOrders': 'can_fulfil_orders',
    'canAcceptReturns': 'can_accept_returns',
    'isPickupPoint': 'is_pickup_point',
    'isSalesChannel': 'is_sales_channel',
}
LOC_ALERT_MAP = {
    'emailOn': 'order_alert_email_on',
    'email': 'order_alert_email',
    'smsOn': 'order_alert_sms_on',
    'mobile': 'order_alert_mobile',
}
LOC_OWNERSHIP = ('own', 'consignment', 'third_party')


def _to_id(value):
    '''"12" or 12 -> 12, anything else -> None.'''
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _require_stock():
    if 'stock.location' not in request.env:
        raise ApiError(500, 'SERVER_ERROR', 'The Inventory (stock) app is not installed')


def _get_location(location_id):
    _require_stock()
    loc = request.env['stock.location'].sudo().with_context(active_test=False).browse(location_id).exists()
    if not loc:
        raise ApiError(404, 'NOT_FOUND', 'Location %s not found' % location_id)
    return loc


def _location_payload(loc):
    return _serialize_location(loc.sudo().with_context(active_test=False))


def _usage_choices():
    try:
        field = request.env['stock.location']._fields['usage']
        return [k for k, _label in field._description_selection(request.env)]
    except Exception:
        return None  # let Odoo validate it


def _build_location_vals(body, loc=None):
    '''
    Validate the API payload. Returns (location_vals, partner_vals).

    `loc` is None for POST (organizationId and name required; an address, if
    given, needs line1/city/postalCode) and the existing record for PATCH
    (every field optional, nested objects are merged, null clears an address
    or the parent).
    '''
    is_update = loc is not None
    Location = request.env['stock.location']
    State = request.env['res.country.state'].sudo()
    errors = {}
    vals = {}
    partner_vals = {}

    def has(field_name):
        return field_name in Location._fields

    unknown = set(body) - LOC_WRITABLE_FIELDS - LOC_READONLY_FIELDS
    if unknown:
        errors['_unknown'] = 'Unknown field(s): %s' % ', '.join(sorted(unknown))
    if is_update and not (set(body) & LOC_WRITABLE_FIELDS):
        raise ApiError(400, 'VALIDATION_ERROR',
                       'Provide at least one of: %s' % ', '.join(sorted(LOC_WRITABLE_FIELDS)))

    # --- organizationId -> company_id (required on create) -------------------
    if 'organizationId' in body or not is_update:
        oid = _to_id(body.get('organizationId'))
        company = request.env['res.company'].sudo().browse(oid).exists() if oid else None
        if not company:
            errors['organizationId'] = 'Required, must be the id of an existing organization'
        elif not is_update or company != loc.company_id:
            if not company.active:
                errors['organizationId'] = 'Organization is archived'
            else:
                vals['company_id'] = company.id

    # --- parentId -> location_id ----------------------------------------------
    if 'parentId' in body:
        if body['parentId'] is None:
            if is_update:
                vals['location_id'] = False
        else:
            pid = _to_id(body['parentId'])
            parent = Location.sudo().with_context(active_test=False).browse(pid).exists() if pid else None
            if not parent:
                errors['parentId'] = 'Must be the id of an existing location, or null'
            elif is_update and parent.id == loc.id:
                errors['parentId'] = 'A location cannot be its own parent'
            else:
                vals['location_id'] = parent.id

    # --- name / barcode / usage -------------------------------------------------
    if 'name' in body or not is_update:
        name = _clean(body.get('name'))
        if not isinstance(name, str):
            errors['name'] = 'Required, must be a non-empty string'
        else:
            vals['name'] = name
    if 'barcode' in body:
        barcode = _clean(body['barcode'])
        if barcode is not None and not isinstance(barcode, str):
            errors['barcode'] = 'Must be a string or null'
        else:
            vals['barcode'] = barcode or False
    if 'usage' in body:
        choices = _usage_choices()
        if not isinstance(body['usage'], str) or (choices is not None and body['usage'] not in choices):
            errors['usage'] = 'Must be one of: %s' % ', '.join(choices or [])
        else:
            vals['usage'] = body['usage']

    # --- standard boolean flags ---------------------------------------------------
    for key, field_name in LOC_FLAG_MAP.items():
        if key in body:
            if not isinstance(body[key], bool):
                errors[key] = 'Must be true or false'
            elif has(field_name):
                vals[field_name] = body[key]

    # --- address -> partner ----------------------------------------------------------
    if 'address' in body:
        addr = body['address']
        if addr is None:
            if is_update:
                partner_vals.update({'street': False, 'street2': False, 'city': False,
                                     'zip': False, 'state_id': False})
        elif not isinstance(addr, dict):
            errors['address'] = 'Must be an object or null'
        else:
            bad = set(addr) - set(LOC_ADDRESS_MAP) - {'stateCode'}
            if bad:
                errors['address'] = 'Unknown key(s): %s' % ', '.join(sorted(bad))
            for key, field_name in LOC_ADDRESS_MAP.items():
                if key not in addr:
                    if not is_update and key in LOC_ADDRESS_REQUIRED:
                        errors['address.%s' % key] = 'Required'
                    continue
                v = _clean(addr[key])
                if v is not None and not isinstance(v, str):
                    errors['address.%s' % key] = 'Must be a string'
                elif v is None and key in LOC_ADDRESS_REQUIRED:
                    errors['address.%s' % key] = 'Cannot be blank (send "address": null to clear the address)'
                else:
                    partner_vals[field_name] = v or False
            if 'stateCode' in addr:
                sc = _clean(addr['stateCode'])
                if sc is None:
                    partner_vals['state_id'] = False
                elif not isinstance(sc, str):
                    errors['address.stateCode'] = 'Must be a string such as "29", or null'
                elif 'l10n_in_tin' not in State._fields:
                    errors['address.stateCode'] = 'Not supported: Indian localization (l10n_in) is not installed'
                else:
                    state = State.search([('l10n_in_tin', '=', sc), ('country_id.code', '=', 'IN')], limit=1)
                    if not state:
                        errors['address.stateCode'] = 'Unknown state code %r' % sc
                    else:
                        partner_vals['state_id'] = state.id
                        partner_vals['country_id'] = state.country_id.id

    # --- contactPhone ------------------------------------------------------------------
    if 'contactPhone' in body:
        phone = _clean(body['contactPhone'])
        if phone is not None and not isinstance(phone, str):
            errors['contactPhone'] = 'Must be a string or null'
        else:
            partner_vals['phone'] = phone or False

    # --- capabilities ---------------------------------------------------------------------
    if 'capabilities' in body:
        caps = body['capabilities']
        if not isinstance(caps, dict):
            errors['capabilities'] = 'Must be an object'
        else:
            bad = set(caps) - set(LOC_CAPABILITY_MAP)
            if bad:
                errors['capabilities'] = 'Unknown key(s): %s' % ', '.join(sorted(bad))
            for key, value in caps.items():
                if key not in LOC_CAPABILITY_MAP:
                    continue
                if not isinstance(value, bool):
                    errors['capabilities.%s' % key] = 'Must be true or false'
                elif has(LOC_CAPABILITY_MAP[key]):
                    vals[LOC_CAPABILITY_MAP[key]] = value

    # --- orderAlerts -------------------------------------------------------------------------
    if 'orderAlerts' in body:
        alerts = body['orderAlerts']
        if not isinstance(alerts, dict):
            errors['orderAlerts'] = 'Must be an object'
        else:
            bad = set(alerts) - set(LOC_ALERT_MAP)
            if bad:
                errors['orderAlerts'] = 'Unknown key(s): %s' % ', '.join(sorted(bad))
            for key, value in alerts.items():
                if key not in LOC_ALERT_MAP:
                    continue
                field_name = LOC_ALERT_MAP[key]
                if key in ('emailOn', 'smsOn'):
                    if not isinstance(value, bool):
                        errors['orderAlerts.%s' % key] = 'Must be true or false'
                    elif has(field_name):
                        vals[field_name] = value
                else:
                    value = _clean(value)
                    if value is not None and not isinstance(value, str):
                        errors['orderAlerts.%s' % key] = 'Must be a string or null'
                    elif key == 'email' and value and not is_valid_email(value.lower()):
                        errors['orderAlerts.email'] = 'Not a valid email address'
                    elif has(field_name):
                        vals[field_name] = value or False
        if not any(k.startswith('orderAlerts') for k in errors):
            def eff(field_name):
                if field_name in vals:
                    return vals[field_name]
                return _val(loc, field_name, False) if is_update else False
            if has('order_alert_email_on') and eff('order_alert_email_on') and not eff('order_alert_email'):
                errors['orderAlerts.email'] = 'Required when emailOn is true'
            if has('order_alert_sms_on') and eff('order_alert_sms_on') and not eff('order_alert_mobile'):
                errors['orderAlerts.mobile'] = 'Required when smsOn is true'

    # --- stockOwnership / isActive -----------------------------------------------------------
    if 'stockOwnership' in body:
        if body['stockOwnership'] not in LOC_OWNERSHIP:
            errors['stockOwnership'] = 'Must be one of: %s' % ', '.join(LOC_OWNERSHIP)
        elif has('stock_ownership'):
            vals['stock_ownership'] = body['stockOwnership']
    if 'isActive' in body:
        if not isinstance(body['isActive'], bool):
            errors['isActive'] = 'Must be true or false'
        else:
            vals['active'] = body['isActive']

    if errors:
        raise ApiError(400, 'VALIDATION_ERROR', 'Invalid request body', errors)
    return vals, partner_vals


def _check_location_conflicts(vals, loc=None):
    '''409 if the barcode is already used by another location of the same organization.'''
    barcode = vals.get('barcode')
    company_id = vals.get('company_id') or (loc.company_id.id if loc else False)
    if not barcode or not company_id:
        return
    Location = request.env['stock.location'].sudo().with_context(active_test=False)
    exclude = [('id', '!=', loc.id)] if loc else []
    if Location.search([('barcode', '=', barcode), ('company_id', '=', company_id)] + exclude, limit=1):
        raise ApiError(409, 'CONFLICT', 'Location already exists',
                       {'barcode': 'Another location of this organization already uses %r' % barcode})


def _apply_location_partner(loc, partner_vals, vals):
    '''
    Store address / phone on a partner that belongs to this location only
    (connector field address_partner_id). A partner shared with another
    location is never edited: a new one is created, starting from the current
    address. Sets vals['address_partner_id'] when a partner is created, or when
    nothing else changes (so the write still bumps api_version).
    '''
    if not partner_vals or 'address_partner_id' not in request.env['stock.location']._fields:
        return
    Partner = request.env['res.partner'].sudo()
    partner = loc.address_partner_id.sudo() if loc else Partner
    if not partner and not any(partner_vals.values()):
        return  # nothing to clear on a location that has no address yet
    if partner:
        used_elsewhere = request.env['stock.location'].sudo().with_context(active_test=False).search_count(
            [('address_partner_id', '=', partner.id), ('id', '!=', loc.id)])
        if not used_elsewhere:
            partner.write(partner_vals)
            if not vals:
                vals['address_partner_id'] = partner.id
            return
    new_vals = {}
    if partner:
        new_vals = {
            'street': partner.street, 'street2': partner.street2, 'city': partner.city,
            'zip': partner.zip, 'state_id': partner.state_id.id, 'country_id': partner.country_id.id,
            'phone': partner.phone,
        }
    new_vals.update(partner_vals)
    new_vals['name'] = vals.get('name') or (loc.name if loc else 'Location')
    company_id = vals.get('company_id') or (loc.company_id.id if loc else False)
    if company_id:
        new_vals['company_id'] = company_id
    vals['address_partner_id'] = Partner.create(new_vals).id



# ===========================================================================
# Family / Product category - served from Odoo's product.category
#   Family            = record with is_family   = True   (no parent)
#   Product category  = record with is_category = True   (parent = its family)
# The API is driven by these two boolean fields, which are plain stored fields
# added by the fivetwo_aassi_connector module (not computed). The API sets them
# on create: family -> is_family=True, category -> is_category=True and
# parent_id = familyId.
# ===========================================================================
PC_FAMILY_WRITABLE = {'name'}
PC_CATEGORY_WRITABLE = {'name', 'familyId'}
PC_READONLY = {'id', 'completeName', 'isFamily', 'isCategory', 'familyName', 'parentId',
               'categoryCount', 'productCount', 'imageUrl'}
# Sizes of the image.mixin fields; ?size=<n> on the image URL picks one
PC_IMAGE_SIZES = {'1920', '1024', '512', '256', '128'}


def _require_model(model_name, app_label):
    if model_name not in request.env:
        raise ApiError(500, 'SERVER_ERROR', 'The %s app is not installed' % app_label)


def _require_product_category():
    _require_model('product.category', 'Inventory / Product')
    model_fields = request.env['product.category']._fields
    if 'is_family' not in model_fields or 'is_category' not in model_fields:
        raise ApiError(500, 'SERVER_ERROR',
                       'Fields is_family / is_category are missing: '
                       'install or upgrade the fivetwo_aassi_connector module')


def _pc_label(family):
    return 'Family' if family else 'Product category'


def _pc_flag(family):
    return 'is_family' if family else 'is_category'


def _product_category_image_url(rec):
    '''Public URL of the category / family image, or None when it has no image.
    Families -> /api/v1/families/<id>/image, categories -> /api/v1/product-categories/<id>/image.
    `unique` changes whenever the record is saved, so browsers/CDNs never show a stale image.'''
    if 'image_1920' not in rec._fields:
        return None
    # bin_size=True returns the size ("12.3 Kb") instead of loading the whole image
    if not rec.with_context(bin_size=True).image_1920:
        return None
    resource = 'families' if _val(rec, 'is_family', False) else 'product-categories'
    unique = rec.write_date.strftime('%Y%m%d%H%M%S') if rec.write_date else ''
    return '%s/api/v1/%s/%s/image?unique=%s' % (rec.get_base_url(), resource, rec.id, unique)


def _product_category_image_response(cat_id, family, size=None):
    '''Streams the image file of a family / product category (used in <img src="...">).'''
    if 'product.category' not in request.env:
        return request.not_found()
    rec = request.env['product.category'].sudo().browse(cat_id).exists()
    if not rec or 'image_1920' not in rec._fields or not rec[_pc_flag(family)]:
        return request.not_found()
    field_name = 'image_%s' % (size if size in PC_IMAGE_SIZES else '1920')
    if not rec.with_context(bin_size=True)[field_name]:
        return request.not_found()
    stream = request.env['ir.binary'].sudo()._get_image_stream_from(rec, field_name)
    return stream.get_response(immutable=True)


def _serialize_product_category(rec):
    '''JSON shape of one family or product category.'''
    parent = rec.parent_id
    # familyId is the parent id, and only when that parent is a family (is_family = True)
    family = parent if (parent and _val(parent, 'is_family', False)) else None
    return {
        'id': str(rec.id),
        'name': rec.name,
        'completeName': _val(rec, 'complete_name', None) or rec.name,
        'isFamily': bool(_val(rec, 'is_family', False)),
        'isCategory': bool(_val(rec, 'is_category', False)),
        'familyId': str(family.id) if family else None,
        'familyName': family.name if family else None,
        'parentId': str(parent.id) if parent else None,
        'categoryCount': len(rec.child_id),
        'productCount': _val(rec, 'product_count', 0) or 0,
        'imageUrl': _product_category_image_url(rec),
    }


def _product_category_payload(rec):
    return _serialize_product_category(rec.sudo())


def _get_product_category(cat_id, family):
    '''Record must exist AND have the matching boolean (is_family / is_category) = True, else 404.'''
    _require_product_category()
    rec = request.env['product.category'].sudo().browse(cat_id).exists()
    if not rec or not rec[_pc_flag(family)]:
        raise ApiError(404, 'NOT_FOUND', '%s %s not found' % (_pc_label(family), cat_id))
    return rec


def _build_product_category_vals(body, family, rec=None):
    '''Validate the payload. Returns vals for product.category.'''
    is_update = rec is not None
    writable = PC_FAMILY_WRITABLE if family else PC_CATEGORY_WRITABLE
    readonly = PC_READONLY | ({'familyId'} if family else set())
    errors, vals = {}, {}

    unknown = set(body) - writable - readonly
    if unknown:
        errors['_unknown'] = 'Unknown field(s): %s' % ', '.join(sorted(unknown))
    if is_update and not (set(body) & writable):
        raise ApiError(400, 'VALIDATION_ERROR',
                       'Provide at least one of: %s' % ', '.join(sorted(writable)))

    if not is_update:  # the booleans are set by the API, never taken from the body
        vals['is_family'] = family
        vals['is_category'] = not family

    if 'name' in body or not is_update:
        name = _clean(body.get('name'))
        if not isinstance(name, str):
            errors['name'] = 'Required, must be a non-empty string'
        else:
            vals['name'] = name

    if not family and ('familyId' in body or not is_update):
        fid = _to_id(body.get('familyId'))
        parent = request.env['product.category'].sudo().browse(fid).exists() if fid else None
        if not parent:
            errors['familyId'] = 'Required, must be the id of an existing family'
        elif not parent.is_family:
            errors['familyId'] = 'Record %s is not a family (is_family is not true)' % parent.id
        else:
            vals['parent_id'] = parent.id

    if errors:
        raise ApiError(400, 'VALIDATION_ERROR', 'Invalid request body', errors)
    return vals


def _check_product_category_conflicts(vals, family, rec=None):
    '''409 if a sibling of the same kind (same parent) already has this name (case-insensitive).'''
    if 'name' not in vals and 'parent_id' not in vals:
        return
    name = vals.get('name') or rec.name
    parent_id = vals.get('parent_id', rec.parent_id.id if rec else False) or False
    domain = [('parent_id', '=', parent_id), (_pc_flag(family), '=', True)]
    if rec:
        domain.append(('id', '!=', rec.id))
    for sibling in request.env['product.category'].sudo().search(domain):
        if (sibling.name or '').strip().lower() == name.strip().lower():
            raise ApiError(409, 'CONFLICT', '%s already exists' % _pc_label(family),
                           {'name': 'Another %s already uses %r here' % (_pc_label(family).lower(), name)})


def _parse_paging(kw, errors):
    limit = offset = None
    if kw.get('limit') not in (None, ''):
        limit = _to_id(kw['limit'])
        if not limit:
            errors['limit'] = 'Must be a positive number'
        else:
            limit = min(limit, 1000)
    if kw.get('offset') not in (None, ''):
        offset = _to_id(kw['offset'])
        if offset is None:
            errors['offset'] = 'Must be a number'
    return limit, offset


def _list_product_categories(kw, family):
    _require_product_category()
    Category = request.env['product.category'].sudo()
    # Logic by boolean: families -> is_family = True, product categories -> is_category = True
    domain = [(_pc_flag(family), '=', True)]
    errors = {}
    if kw.get('name'):
        domain.append(('name', 'ilike', kw['name']))
    if not family and kw.get('familyId') not in (None, ''):
        fid = _to_id(kw['familyId'])
        parent = Category.browse(fid).exists() if fid else None
        if not parent or not parent.is_family:
            errors['familyId'] = 'Must be the id of an existing family (is_family = True)'
        else:
            domain.append(('parent_id', '=', fid))
    limit, offset = _parse_paging(kw, errors)
    if errors:
        raise ApiError(400, 'VALIDATION_ERROR', 'Invalid query parameters', errors)

    total = Category.search_count(domain)
    # complete_name is not stored in this Odoo version, so it cannot be used in ORDER BY
    # bin_size: only check whether each record has an image, never load the image data
    records = Category.with_context(bin_size=True).search(
        domain, order='name, id', limit=limit, offset=offset or 0)
    return _json({'success': True, 'total': total,
                  'data': [_serialize_product_category(r) for r in records]})


def _create_product_category(family):
    _require_product_category()
    user = _token_user()
    body = _read_json_body()
    vals = _build_product_category_vals(body, family)
    _check_product_category_conflicts(vals, family)
    # Runs with the token user's access rights (not sudo).
    with request.env.cr.savepoint():
        rec = request.env['product.category'].with_user(user).create(vals)
    _logger.info("create_%s: id=%s by user=%s", _pc_label(family).lower().replace(' ', '_'), rec.id, user.id)
    return _json({'success': True, 'data': _product_category_payload(rec)}, 201)


def _update_product_category(cat_id, family):
    user = _token_user()
    body = _read_json_body()
    rec = _get_product_category(cat_id, family)
    vals = _build_product_category_vals(body, family, rec)
    _check_product_category_conflicts(vals, family, rec)
    with request.env.cr.savepoint():
        rec.with_user(user).write(vals)
    rec.invalidate_recordset()
    _logger.info("update_%s: id=%s by user=%s fields=%s",
                 _pc_label(family).lower().replace(' ', '_'), rec.id, user.id, sorted(vals))
    return _json({'success': True, 'data': _product_category_payload(rec)})


def _delete_product_category(cat_id, family):
    user = _token_user()
    rec = _get_product_category(cat_id, family)
    deleted_id = str(rec.id)
    label = _pc_label(family)
    if rec.child_id:  # DB-level cascade would silently delete them
        raise ApiError(409, 'HAS_CHILDREN',
                       '%s has sub-categories. Delete or move them first.' % label,
                       {'childIds': [str(c.id) for c in rec.child_id]})
    count = _val(rec, 'product_count', 0) or 0
    if count:
        raise ApiError(409, 'IN_USE',
                       '%s is used by %s product(s). Move them to another category first.' % (label, count),
                       {'productCount': count})
    try:
        with request.env.cr.savepoint():
            rec.with_user(user).unlink()
    except AccessError:
        raise
    except (UserError, ValidationError) + ((IntegrityError,) if IntegrityError else ()) as e:
        details = {'reason': str(e)} if isinstance(e, (UserError, ValidationError)) else None
        raise ApiError(409, 'IN_USE',
                       '%s cannot be deleted (it is Odoo master data or still referenced).' % label, details)
    _logger.info("delete_%s: id=%s by user=%s", label.lower().replace(' ', '_'), deleted_id, user.id)
    return _json({'success': True, 'data': {'id': deleted_id, 'deleted': True}})


class JwtController(http.Controller):

    @http.route('/api/http/hello', type='http', auth='public', csrf=False, cors='*')
    @jwt_request.middlewares('api_key')
    def hello(self, **kw):
        return jwt_request.response({ 'message': 'hello!', 'key_info': jwt_request.data.get('key_info') })
    
        # -----------------------------------------------------------------------
    # LIST a user's tokens  ->  GET /api/http/tokens
    # Credentials: Authorization: Basic base64(email:password)
    #              or query parameters ?email=...&password=...
    # Returns the user's non-expired tokens, newest first.
    # ?includeExpired=true also returns expired ones.
    # -----------------------------------------------------------------------
    @http.route('/api/http/tokens', type='http', auth='public', methods=['GET', 'POST'], csrf=False, cors='*')
    def list_tokens(self, **kw):
        def reply(payload, status):
            return _json(payload, status)

        try:
            # JSON body is only read for POST
            body = {}
            if request.httprequest.method == 'POST':
                try:
                    raw = request.httprequest.get_data(as_text=True)
                    body = json.loads(raw) if raw else {}
                    if not isinstance(body, dict):
                        body = {}
                except Exception:
                    body = {}

            auth = request.httprequest.authorization
            if auth and (auth.type or '').lower() == 'basic' and auth.username:
                email, password = auth.username, auth.password
            else:
                email = body.get('email') or body.get('login') or kw.get('email')
                password = body.get('password') or kw.get('password')

            if not email or not password:
                return reply({
                    'status': "failure",
                    'message': "Email and password are required",
                    'status_message': "missing",
                }, 400)

            user = request.env['res.users'].sudo().search([('login', '=', email)], limit=1)
            if not user:
                return reply({
                    'status': "failure",
                    'message': "You have not Registered, Please Register.",
                    'status_message': "notfound",
                }, 404)

            uid = jwt_request.login(email, password, with_token=False)
            try:
                request.session.logout()  # stay stateless, no session cookie
            except Exception:
                pass
            if not uid or uid != user.id:
                return reply({
                    'status': "failure",
                    'message': "Invalid Email Or Password",
                    'status_message': "invalid",
                }, 401)

            include_expired = str(
                kw.get('includeExpired') or body.get('includeExpired') or ''
            ).lower() in ('1', 'true', 'yes')
            now = odoo_fields.Datetime.now()
            domain = [('user_id', '=', user.id)]
            if not include_expired:
                domain.append(('expires', '>', now))
            tokens = request.env['jwt_provider.access_token'].sudo().search(
                domain, order='create_date desc, id desc')

            def iso(dt):
                return dt.strftime('%Y-%m-%dT%H:%M:%SZ') if dt else None

            data = [{
                'id': t.id,
                'accessToken': t.token,
                'issuedAt': iso(t.create_date),
                'expiresAt': iso(t.expires),
                'isExpired': not t.expires or t.expires <= now,
            } for t in tokens]
            latest = next((t for t in data if not t['isExpired']), None)

            return reply({
                'status': "success",
                'message': "Tokens fetched successfully",
                'status_message': "success",
                'id': user.id,
                'data': {
                    'latestToken': latest,
                    'count': len(data),
                    'tokens': data,
                },
            }, 200)

        except Exception as e:
            _logger.exception("list_tokens failed")
            return reply({
                'status': "failure",
                'message': str(e),
                'status_message': "error",
            }, 500)

    # -----------------------------------------------------------------------
    # DELETE one of the user's tokens by id
    #   DELETE /api/http/tokens/<id>
    #   DELETE|POST /api/http/tokens/delete   body {"id": 12}  or  ?id=12
    # Credentials: Basic Auth, or JSON body / query params (email + password).
    # A user can only delete their own tokens.
    # -----------------------------------------------------------------------
    @http.route(['/api/http/tokens/<int:token_id>', '/api/http/tokens/delete'],
                type='http', auth='public', methods=['DELETE', 'POST'], csrf=False, cors='*')
    def delete_token(self, token_id=None, **kw):
        def reply(payload, status):
            return _json(payload, status)

        try:
            body = {}
            raw = request.httprequest.get_data(as_text=True)
            if raw:
                try:
                    body = json.loads(raw)
                    if not isinstance(body, dict):
                        body = {}
                except Exception:
                    body = {}

            auth = request.httprequest.authorization
            if auth and (auth.type or '').lower() == 'basic' and auth.username:
                email, password = auth.username, auth.password
            else:
                email = body.get('email') or body.get('login') or kw.get('email')
                password = body.get('password') or kw.get('password')

            if not email or not password:
                return reply({
                    'status': "failure",
                    'message': "Email and password are required",
                    'status_message': "missing",
                }, 400)

            # token id: path > body > query
            raw_id = token_id or body.get('id') or body.get('tokenId') or kw.get('id') or kw.get('tokenId')
            try:
                token_id = int(raw_id)
            except (TypeError, ValueError):
                return reply({
                    'status': "failure",
                    'message': "A valid token id is required",
                    'status_message': "missing_id",
                }, 400)

            user = request.env['res.users'].sudo().search([('login', '=', email)], limit=1)
            if not user:
                return reply({
                    'status': "failure",
                    'message': "You have not Registered, Please Register.",
                    'status_message': "notfound",
                }, 404)

            uid = jwt_request.login(email, password, with_token=False)
            try:
                request.session.logout()
            except Exception:
                pass
            if not uid or uid != user.id:
                return reply({
                    'status': "failure",
                    'message': "Invalid Email Or Password",
                    'status_message': "invalid",
                }, 401)

            token = request.env['jwt_provider.access_token'].sudo().search(
                [('id', '=', token_id), ('user_id', '=', user.id)], limit=1)
            if not token:
                return reply({
                    'status': "failure",
                    'message': "Token not found",
                    'status_message': "token_not_found",
                }, 404)

            token.unlink()
            return reply({
                'status': "success",
                'message': "Token deleted successfully",
                'status_message': "success",
                'id': user.id,
                'data': {'deletedTokenId': token_id},
            }, 200)

        except Exception as e:
            _logger.exception("delete_token failed")
            return reply({
                'status': "failure",
                'message': str(e),
                'status_message': "error",
            }, 500)

    @http.route('/api/http/login', type='jsonrpc', auth='public', csrf=False, cors='*', methods=['POST'])
    def login(self, email=None, password=None, **kw):
        params = json.loads(request.httprequest.get_data(as_text=True) or "{}")
        email = email
        password = password
        token = jwt_request.login(email, password)

        login_email = request.env['res.users'].sudo().search([('login', '=', email)])
        if login_email:
            if token:
                login_orm = request.env['res.users'].sudo().search([('login', '=', email)])

                res = {
                "accessToken": token,
                "status": "success",
                "message": "Login Successfully",
                'status_message':"success",
                'data': {
                    'email':login_orm['email'],
                    'name':login_orm['name'],
                    'partner_id':login_orm['partner_id'].id,
                    'language':login_orm['lang'],
                    'id':login_orm['id'],
                    'employee_id': login_orm['employee_id'].id,
                    'default_company':login_orm['company_id'].id,
                }
                }
                return res

            else:
                res={
                    'status':"failure",
                    'message':"Invalid Email Or Password",
                    'status_message':"invalid"
                }
                return res
        else:
            res={
                'status':"failure",
                'message':"You have not Registered, Please Register.",
                'status_message':"notfound"

            }
            return res


    # @http.route('/api/mech/companies', type='jsonrpc', auth='public', methods=['POST'],csrf=False, cors='*')
    # def get_companies(self, **kw):
    #     # base_url = request.httprequest.host_url.rstrip('/')
    #     companies = request.env['res.company'].sudo().search([])
    #     return _response(True, 200, {'companies': [{
    #         'id': company.id,
    #         'name': company.name,
    #         # 'logoUrl': '%s/web/binary/company_logo?company=%d' % (base_url, company.id),
    #         'email': company.email or None,
    #         'phone': company.phone or None,
    #     } for company in companies]})



    # @http.route('/api/mech/test', type='http',
    #         auth='public', methods=['GET'], csrf=False)
    # def test_api(self, **kwargs):
    #     return request.make_json_response({
    #         'success': True,
    #         'message': 'API is working'
    # })
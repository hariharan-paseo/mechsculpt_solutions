# -*- coding: utf-8 -*-
import json

from odoo import http
from odoo.http import request, Response
from odoo.exceptions import AccessError

from odoo.addons.paseo_ms_jwt_auth.controllers.helpers import (
    CONTENT_TYPE, STATUS_OK, STATUS_ERROR, STATUS_UNAUTHORIZED, GET_PARAMS,
)
from odoo.addons.paseo_ms_jwt_auth.controllers.main import _jwt_authenticate, _as_user_env

STATUS_NOT_FOUND = {'status': 404}
STATUS_FORBIDDEN = {'status': 403}


def _json_error(message, status=STATUS_ERROR):
    return Response(json.dumps({'message': message}), **CONTENT_TYPE, **status)


def _json_success(data, status=STATUS_OK):
    return Response(json.dumps(data), **CONTENT_TYPE, **status)


def _company_to_dict(company):
    return {
        "id": company.id,
        "name": company.name,
        "company_registry": company.company_registry or "",
        "vat": company.vat or "",
        "street": company.street or "",
        "street2": company.street2 or "",
        "city": company.city or "",
        "zip": company.zip or "",
        "state_id": company.state_id.id or False,
        "state_name": company.state_id.name or "",
        "country_id": company.country_id.id or False,
        "country_name": company.country_id.name or "",
        "phone": company.phone or "",
        "mobile": company.mobile or "",
        "email": company.email or "",
        "website": company.website or "",
        "currency_id": company.currency_id.id or False,
        "currency_name": company.currency_id.name or "",
        "parent_id": company.parent_id.id or False,
        "active": company.active,
        "create_date": company.create_date.isoformat() if company.create_date else False,
        "write_date": company.write_date.isoformat() if company.write_date else False,
    }


class CompanyMasterApiController(http.Controller):

    # ------------------------------------------------------------ List companies -------------------------------------
    @http.route("/api/companies", **GET_PARAMS)
    def api_company_list(self, **kwargs):
        try:
            uid, _payload = _jwt_authenticate()
        except Exception as e:
            return _json_error(str(e), STATUS_UNAUTHORIZED)

        env = _as_user_env(uid)

        try:
            limit = int(kwargs.get("limit", 80))
            offset = int(kwargs.get("offset", 0))
        except ValueError:
            return _json_error("limit and offset must be integers")

        search = (kwargs.get("search") or "").strip()
        show_inactive = (kwargs.get("active") or "").lower() == "all"

        domain = []
        if not show_inactive:
            domain.append(("active", "=", True))
        if search:
            domain.append(("name", "ilike", search))

        try:
            Company = env["res.company"]
            total = Company.search_count(domain)
            companies = Company.search(domain, limit=limit, offset=offset, order="id asc")
            result = {
                "total": total,
                "limit": limit,
                "offset": offset,
                "companies": [_company_to_dict(c) for c in companies],
            }
            return _json_success(result)
        except AccessError as e:
            return _json_error(str(e), STATUS_FORBIDDEN)

    # ------------------------------------------------------------ Get single company ----------------------------------
    @http.route("/api/companies/<int:company_id>", **GET_PARAMS)
    def api_company_get(self, company_id, **kwargs):
        try:
            uid, _payload = _jwt_authenticate()
        except Exception as e:
            return _json_error(str(e), STATUS_UNAUTHORIZED)

        env = _as_user_env(uid)
        try:
            company = env["res.company"].browse(company_id)
            if not company.exists():
                return _json_error("Company not found", STATUS_NOT_FOUND)
            # exists() alone doesn't trigger an ACL check; force a read
            company.name  # noqa: B018  (triggers access check / raises AccessError)
            return _json_success(_company_to_dict(company))
        except AccessError as e:
            return _json_error(str(e), STATUS_FORBIDDEN)

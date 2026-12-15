# -*- coding: utf-8 -*-
"""
MechSculpt ESS - app information (privacy policy, account deletion, version control)

GET /api/mech/app/privacy-policy      public, ?company_id=1   (or Bearer token -> employee's company)
GET /api/mech/app/account-deletion    public, ?company_id=1   (or Bearer token)
GET /api/mech/app/terms-of-use        public, ?company_id=1   (or Bearer token)   - new in 20.0.1.7.0
GET /api/mech/app/version             public, ?platform=android&version=1.4.0&build=40  (Bearer optional)
GET /api/mech/app/versions            public, ?platform=android&page=1&limit=20

Public web pages (links for Google Play / App Store listings):
GET /mobile/privacy-policy?company_id=1
GET /mobile/account-deletion?company_id=1
GET /mobile/terms-of-use?company_id=1

Texts are edited in Settings > General Settings > Mobile App.
Versions are kept in Employees > Configuration > Mobile App Versions.
"""
import logging

from markupsafe import Markup, escape

from odoo import fields, http
from odoo.http import request
from odoo.tools.mail import html2plaintext

from .api_mech import _response, _json_api, _pagination, _page_info
from .api_employee import _employee_token, _iso
from ..models.mobile_app_version import PLATFORMS, VERSION_RE

_logger = logging.getLogger(__name__)

PLATFORM_VALUES = [p[0] for p in PLATFORMS]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _optional_employee(kw):
    '''The logged-in employee when a valid token is sent, else an empty record (never an error).'''
    record, error = _employee_token(kw)
    if error or not record.employee_id.active:
        return request.env['hr.employee'].sudo().browse()
    return record.employee_id.sudo()


def _resolve_company(kw):
    '''
    Company whose texts are shown:
    the logged-in employee's company, else ?company_id=, else the main company.

    Returns (company, None) or (None, error_response).
    '''
    employee = _optional_employee(kw)
    if employee:
        return employee.company_id.sudo(), None

    Company = request.env['res.company'].sudo()
    company_id = str(kw.get('company_id') or kw.get('companyId') or '').strip()
    if company_id:
        if not company_id.isdigit():
            return None, _response(False, 400, {'message': "company_id must be a number"})
        company = Company.browse(int(company_id)).exists()
        if not company or not company.active:
            return None, _response(False, 404, {'message': "Company not found"})
        return company, None

    company = request.env.ref('base.main_company', raise_if_not_found=False) or Company.search([], limit=1)
    return company.sudo(), None


def _render(html, company):
    '''Fill {company_name} and return (html, plain_text).'''
    html = str(html or '').replace('{company_name}', str(escape(company.name or '')))
    return html, html2plaintext(html).strip() if html else ''


def _section(key, title, html, company):
    content, text = _render(html, company)
    return {'key': key, 'title': title, 'content': content, 'contentText': text}


def _company_info(company):
    return {'id': company.id, 'name': company.name}


def _privacy_data(company):
    sections = [
        _section('privacy_policy', "Privacy Policy", company.mobile_privacy_policy, company),
        _section('ot_rules', "Overtime (OT) Rules", company.mobile_ot_rules, company),
    ]
    return {
        'title': "Privacy Policy",
        'company': _company_info(company),
        'updatedAt': _iso(company.mobile_privacy_policy_updated_on),
        'sections': sections,
        # both sections joined, for apps that show one web view
        'content': '\n'.join(s['content'] for s in sections if s['content']),
    }


def _account_deletion_data(company):
    section = _section('account_deletion', "Account Deletion Instructions",
                       company.mobile_account_deletion, company)
    base_url = request.env['ir.config_parameter'].sudo().get_str('web.base.url') or ''
    return {
        'title': section['title'],
        'company': _company_info(company),
        'updatedAt': _iso(company.mobile_account_deletion_updated_on),
        'content': section['content'],
        'contentText': section['contentText'],
        'webUrl': '%s/mobile/account-deletion?company_id=%s' % (base_url.rstrip('/'), company.id),
        # POST here (Bearer) to send the deletion request to HR
        'requestEndpoint': '/api/mech/employee/account/delete-request',
    }


def _terms_data(company):
    section = _section('terms_of_use', "Terms of Use", company.mobile_terms_of_use, company)
    base_url = request.env['ir.config_parameter'].sudo().get_str('web.base.url') or ''
    return {
        'title': section['title'],
        'company': _company_info(company),
        'updatedAt': _iso(company.mobile_terms_of_use_updated_on),
        'content': section['content'],
        'contentText': section['contentText'],
        'webUrl': '%s/mobile/terms-of-use?company_id=%s' % (base_url.rstrip('/'), company.id),
    }


_PAGE = Markup("""<!DOCTYPE html>
<html lang="en"><head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>%(title)s - %(company)s</title>
<style>
 body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Arial,sans-serif;
      max-width:760px;margin:0 auto;padding:24px 18px;line-height:1.6;color:#1f2933}
 h1{font-size:1.5rem;margin-bottom:4px} h3{font-size:1.25rem} h4{font-size:1.05rem;margin-bottom:4px}
 .meta{color:#6b7280;font-size:.9rem;margin-bottom:24px}
 hr{border:0;border-top:1px solid #e5e7eb;margin:28px 0}
</style></head><body>
<h1>%(company)s</h1>
<div class="meta">Last updated: %(updated)s</div>
%(body)s
</body></html>""")


def _html_page(title, company, updated_on, sections_html):
    body = Markup('<hr/>').join(Markup(html) for html in sections_html if html)
    html = _PAGE % {
        'title': title,
        'company': company.name or '',
        'updated': updated_on.strftime('%d %b %Y') if updated_on else '-',
        'body': body,
    }
    return request.make_response(html, headers=[('Content-Type', 'text/html; charset=utf-8')])


# ---------------------------------------------------------------------------
# controller
# ---------------------------------------------------------------------------
class MechAppInfoController(http.Controller):

    # ---------------- privacy policy + OT rules -----------------------------
    @http.route('/api/mech/app/privacy-policy', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def privacy_policy(self, **kw):
        company, error = _resolve_company(kw)
        if error:
            return error
        return _response(True, 200, {
            'message': "Privacy policy fetched successfully",
            **_privacy_data(company),
        })

    @http.route('/mobile/privacy-policy', type='http', auth='public', methods=['GET'],
                csrf=False, save_session=False)
    def privacy_policy_page(self, **kw):
        company, error = _resolve_company(kw)
        if error:
            return request.not_found()
        sections = [_render(company.mobile_privacy_policy, company)[0],
                    _render(company.mobile_ot_rules, company)[0]]
        return _html_page("Privacy Policy", company, company.mobile_privacy_policy_updated_on, sections)

    # ---------------- account deletion instructions -------------------------
    @http.route('/api/mech/app/account-deletion', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def account_deletion(self, **kw):
        company, error = _resolve_company(kw)
        if error:
            return error
        return _response(True, 200, {
            'message': "Account deletion instructions fetched successfully",
            **_account_deletion_data(company),
        })

    @http.route('/mobile/account-deletion', type='http', auth='public', methods=['GET'],
                csrf=False, save_session=False)
    def account_deletion_page(self, **kw):
        company, error = _resolve_company(kw)
        if error:
            return request.not_found()
        return _html_page("Account Deletion", company, company.mobile_account_deletion_updated_on,
                          [_render(company.mobile_account_deletion, company)[0]])

    # ---------------- terms of use (new in 20.0.1.7.0) -----------------------
    @http.route('/api/mech/app/terms-of-use', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def terms_of_use(self, **kw):
        company, error = _resolve_company(kw)
        if error:
            return error
        return _response(True, 200, {
            'message': "Terms of use fetched successfully",
            **_terms_data(company),
        })

    @http.route('/mobile/terms-of-use', type='http', auth='public', methods=['GET'],
                csrf=False, save_session=False)
    def terms_of_use_page(self, **kw):
        company, error = _resolve_company(kw)
        if error:
            return request.not_found()
        return _html_page("Terms of Use", company, company.mobile_terms_of_use_updated_on,
                          [_render(company.mobile_terms_of_use, company)[0]])

    # ---------------- version control ---------------------------------------
    @http.route('/api/mech/app/version', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def app_version(self, **kw):
        platform = str(kw.get('platform') or '').strip().lower()
        version = str(kw.get('version') or kw.get('app_version') or '').strip()
        build = str(kw.get('build') or kw.get('build_number') or kw.get('buildNumber') or '').strip()

        if platform not in PLATFORM_VALUES:
            return _response(False, 400, {'message': "platform must be one of: %s" % ', '.join(PLATFORM_VALUES)})
        if not version and not build:
            return _response(False, 400, {'message': "Send the app version or build number"})
        if version and not VERSION_RE.match(version):
            return _response(False, 400, {'message': "version must look like 1.4.2"})
        if build and not build.isdigit():
            return _response(False, 400, {'message': "build must be a number"})
        build = int(build) if build else 0

        info = request.env['mech.app.version'].sudo()._update_info(platform, build=build, version=version)

        # remember which build the logged-in employee uses (shown on the employee's Mobile App tab)
        employee = _optional_employee(kw)
        if employee:
            employee.write({
                'mobile_app_platform': platform,
                'mobile_app_version': version or employee.mobile_app_version,
                'mobile_app_build': build or employee.mobile_app_build,
                'mobile_app_last_seen': fields.Datetime.now(),
            })

        if not info['latest']:
            message = "No release published for this platform yet"
        elif info['forceUpdate']:
            message = "A mandatory update is available. Please update the app to continue"
        elif info['updateAvailable']:
            message = "A new version of the app is available"
        else:
            message = "You are using the latest version"

        # Profile "Version 1.1.4" and the Update required screen (7 Dec 2026 list):
        # current / latest / min_required / release_notes[]
        latest = info.get('latest') or {}
        current = info.get('current') or {}
        min_build = latest.get('minSupportedBuild')
        min_release = request.env['mech.app.version'].sudo().search([
            ('platform', '=', platform), ('build_number', '>=', min_build or 0)],
            order='build_number asc', limit=1) if min_build else None
        notes = []
        for release in (info.get('changes') or ([latest] if latest else [])):
            for line in (release.get('releaseNotes') or '').splitlines():
                line = line.strip().lstrip('-•*').strip()
                if line and line not in notes:
                    notes.append(line)
        return _response(True, 200, {
            'message': message,
            'platform': platform,
            'yourVersion': version or None,
            'yourBuild': build or None,
            **info,
            'currentVersion': version or current.get('version'),
            'latestVersion': latest.get('version'),
            'minRequired': {
                'build': min_build,
                'version': min_release.version_name if min_release else None,
            } if min_build else None,
            'releaseNotes': notes,
            'checkedAt': _iso(fields.Datetime.now()),
        })

    @http.route('/api/mech/app/versions', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def app_versions(self, **kw):
        platform = str(kw.get('platform') or '').strip().lower()
        if platform and platform not in PLATFORM_VALUES:
            return _response(False, 400, {'message': "platform must be one of: %s" % ', '.join(PLATFORM_VALUES)})
        page, limit, offset, error = _pagination(kw)
        if error:
            return error

        domain = [('published', '=', True)]
        if platform:
            domain.append(('platform', '=', platform))
        Version = request.env['mech.app.version'].sudo()
        total = Version.search_count(domain)
        versions = Version.search(domain, offset=offset, limit=limit, order='release_date desc, build_number desc')
        return _response(True, 200, {
            'versions': [v._api_data() for v in versions],
            'count': len(versions),
            'pagination': _page_info(page, limit, total),
        })

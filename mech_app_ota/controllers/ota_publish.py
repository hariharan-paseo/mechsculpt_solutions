# -*- coding: utf-8 -*-
"""
Upload and publish OTA bundles from a build machine.

Authorization: Bearer <Odoo API key> of a user in the OTA Manager group. The mobile app's
login tokens do NOT work here. Create the key in Odoo: your avatar > My Preferences >
Account Security > New API Key.

GET  /api/mech/app/ota/bundles?platform=android&build=42
POST /api/mech/app/ota/bundles                  multipart: file, platform, build, name, ...
POST /api/mech/app/ota/bundles/<id>/publish     {"rollout_percent": 10}
POST /api/mech/app/ota/bundles/<id>/rollout     {"rollout_percent": 50}
POST /api/mech/app/ota/bundles/<id>/rollback
"""
import functools
import hashlib
import logging

from odoo import http
from odoo.exceptions import AccessError, UserError
from odoo.http import request
from odoo.tools.binary import BinaryBytes

from odoo.addons.jwt_provider2.controllers.api_mech import _body, _response

from ..models.mech_app_bundle import BUNDLE_FILE_NAMES, MAX_ZIP_SIZE

_logger = logging.getLogger(__name__)

TRUE_VALUES = ('1', 'true', 'yes', 'on')
# an upload that doesn't say otherwise reaches only a small share of devices first
DEFAULT_ROLLOUT = 10


class _Refused(Exception):
    def __init__(self, status, message, **data):
        super().__init__(message)
        self.status, self.data = status, dict(data, message=message)


def _publisher_api(func):
    """API key only (never a browser session), OTA Manager only, errors as JSON."""
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            if not (request.httprequest.headers.get('Authorization') or '').lower().startswith('bearer '):
                raise _Refused(401, "Send an Odoo API key: Authorization: Bearer <key>")
            if not request.env.user.has_group('mech_app_ota.group_ota_manager'):
                raise _Refused(403, "This user is not an OTA Manager")
            result = func(*args, **kwargs)
            request.env.flush_all()
            return result
        except _Refused as exc:
            request.env.cr.rollback()
            return _response(False, exc.status, exc.data)
        except AccessError as exc:
            request.env.cr.rollback()
            return _response(False, 403, {'message': str(exc)})
        except UserError as exc:                 # includes ValidationError
            request.env.cr.rollback()
            return _response(False, 400, {'message': str(exc)})
        except Exception:
            _logger.exception("OTA publish API error")
            request.env.cr.rollback()
            return _response(False, 500, {'message': "Something went wrong. Please try again"})
    return wrapper


def _route(path, method):
    return http.route(path, type='http', auth='bearer', bearer_scope='rpc', methods=[method],
                      csrf=False, save_session=False)


def _integer(value, name, minimum, maximum):
    text = str(value if value is not None else '').strip()
    if not (text.isascii() and text.isdigit() and minimum <= int(text) <= maximum):
        raise _Refused(400, "%s must be a number from %d to %d" % (name, minimum, maximum))
    return int(text)


def _data(bundle):
    return {
        'id': bundle.id,
        'name': bundle.name,
        'platform': bundle.platform,
        'runtimeBuild': bundle.runtime_build,
        'bundleVersion': bundle.bundle_version,
        'state': bundle.state,
        'rolloutPercent': bundle.rollout_percent,
        'mandatory': bundle.mandatory,
        'sha256': bundle.sha256,
        'sizeBytes': bundle.size_bytes,
        'publishedAt': bundle.published_at.isoformat() + 'Z' if bundle.published_at else None,
        'counts': {
            'downloaded': bundle.downloaded_count,
            'applied': bundle.applied_count,
            'failed': bundle.failed_count,
            'rolledBack': bundle.rolled_back_count,
        },
    }


def _bundle(bundle_id):
    bundle = request.env['mech.app.bundle'].browse(bundle_id).exists()
    if not bundle:
        raise _Refused(404, "Bundle not found")
    return bundle


def _ok(message, bundle, status=200):
    return _response(True, status, {'message': message, 'bundle': _data(bundle)})


class MechOtaPublishController(http.Controller):

    @_route('/api/mech/app/ota/bundles', 'GET')
    @_publisher_api
    def bundles(self, **kw):
        domain = []
        if kw.get('platform'):
            domain.append(('platform', '=', kw['platform']))
        if kw.get('build'):
            domain.append(('runtime_build', '=', _integer(kw['build'], 'build', 1, 999999999)))
        rows = request.env['mech.app.bundle'].search(domain, limit=50, order='id desc')
        return _response(True, 200, {'bundles': [_data(b) for b in rows]})

    @_route('/api/mech/app/ota/bundles', 'POST')
    @_publisher_api
    def upload(self, **kw):
        form = request.httprequest.form
        upload = request.httprequest.files.get('file')
        platform = (form.get('platform') or '').strip().lower()
        if platform not in BUNDLE_FILE_NAMES:
            raise _Refused(400, "platform must be one of: %s" % ', '.join(BUNDLE_FILE_NAMES))
        build = _integer(form.get('build'), 'build', 1, 999999999)
        rollout = _integer(form.get('rollout_percent') or DEFAULT_ROLLOUT, 'rollout_percent', 0, 100)
        if not upload:
            raise _Refused(400, "file (the bundle zip) is required")
        content = upload.read(MAX_ZIP_SIZE + 1)
        if len(content) > MAX_ZIP_SIZE:
            raise _Refused(400, "The zip must be smaller than 50 MB")

        Bundle = request.env['mech.app.bundle']
        # a retried build job must not create the same bundle twice
        same = Bundle.search([
            ('platform', '=', platform), ('runtime_build', '=', build), ('state', '!=', 'rolled_back'),
            ('sha256', '=', hashlib.sha256(content).hexdigest())], limit=1)
        if same:
            raise _Refused(409, "This zip is already uploaded as bundle version %d" % same.bundle_version,
                           bundle=_data(same))

        values = {
            'name': (form.get('name') or '').strip() or (upload.filename or 'OTA bundle'),
            'platform': platform,
            'runtime_build': build,
            'bundle_file': BinaryBytes(content),
            'bundle_filename': upload.filename,
            'release_notes': (form.get('release_notes') or '').strip() or False,
            'mandatory': (form.get('mandatory') or '').strip().lower() in TRUE_VALUES,
            'rollout_percent': rollout,
        }
        if form.get('app_version'):
            values['app_version'] = form['app_version'].strip()
        bundle = Bundle.create(values)
        publish = (form.get('publish') or '').strip().lower() in TRUE_VALUES
        if publish:
            bundle.action_publish()     # any refusal here also undoes the upload
        return _ok("Bundle published" if publish else "Bundle uploaded as draft", bundle, 201)

    @_route('/api/mech/app/ota/bundles/<int:bundle_id>/publish', 'POST')
    @_publisher_api
    def publish(self, bundle_id, **kw):
        bundle = _bundle(bundle_id)
        if bundle.state != 'draft':
            raise _Refused(409, "Only a draft bundle can be published", bundle=_data(bundle))
        body = _body()
        if body.get('rollout_percent') is not None:
            bundle.rollout_percent = _integer(body['rollout_percent'], 'rollout_percent', 0, 100)
        bundle.action_publish()
        return _ok("Bundle published", bundle)

    @_route('/api/mech/app/ota/bundles/<int:bundle_id>/rollout', 'POST')
    @_publisher_api
    def rollout(self, bundle_id, **kw):
        bundle = _bundle(bundle_id)
        if bundle.state == 'rolled_back':
            raise _Refused(409, "This bundle was rolled back", bundle=_data(bundle))
        bundle.rollout_percent = _integer(_body().get('rollout_percent'), 'rollout_percent', 0, 100)
        return _ok("Rollout set to %d%%" % bundle.rollout_percent, bundle)

    @_route('/api/mech/app/ota/bundles/<int:bundle_id>/rollback', 'POST')
    @_publisher_api
    def rollback(self, bundle_id, **kw):
        bundle = _bundle(bundle_id)
        if bundle.state != 'published':
            raise _Refused(409, "Only a published bundle can be rolled back", bundle=_data(bundle))
        bundle.action_rollback()
        return _ok("Bundle rolled back", bundle)

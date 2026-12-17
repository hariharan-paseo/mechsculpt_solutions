# -*- coding: utf-8 -*-
import hashlib
import io
import posixpath
import zipfile

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from odoo.addons.jwt_provider2.models.mobile_app_version import PLATFORMS

MAX_ZIP_SIZE = 50 * 1024 * 1024
MAX_UNZIPPED_SIZE = 200 * 1024 * 1024
BUNDLE_FILE_NAMES = {'android': 'index.android.bundle', 'ios': 'main.jsbundle'}
# a device that could not install a bundle this many times is not offered it again
MAX_FAILURES = 3
# what a published / rolled back bundle may never change: devices cache the file by bundle id
LOCKED_FIELDS = {'bundle_file', 'platform', 'runtime_build', 'bundle_version'}
TRANSITIONS = {('draft', 'published'), ('published', 'rolled_back')}


def check_bundle_zip(content, platform):
    """Raise ValidationError unless `content` is a usable bundle zip for this platform."""
    if len(content) >= MAX_ZIP_SIZE:
        raise ValidationError(_("The zip must be smaller than 50 MB."))
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            infos = archive.infolist()
            for info in infos:
                name = info.filename.replace('\\', '/')
                if name.startswith('/') or '..' in name.split('/'):
                    raise ValidationError(_("The zip contains an unsafe path: %s", info.filename))
            if sum(info.file_size for info in infos) > MAX_UNZIPPED_SIZE:
                raise ValidationError(_("The unzipped content is larger than 200 MB."))
            expected = BUNDLE_FILE_NAMES[platform]
            if not any(posixpath.basename(i.filename) == expected and i.file_size for i in infos):
                raise ValidationError(_("The zip has no %(file)s file. Is it the %(platform)s bundle?",
                                        file=expected, platform=dict(PLATFORMS)[platform]))
            if archive.testzip():
                raise ValidationError(_("The zip file is damaged."))
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError):
        # RuntimeError: password protected, NotImplementedError: unknown compression
        raise ValidationError(_("Upload a normal (unencrypted) .zip file."))


class MechAppBundle(models.Model):
    _name = 'mech.app.bundle'
    _description = 'Mobile App OTA Bundle'
    _order = 'platform, runtime_build desc, bundle_version desc'

    name = fields.Char(required=True, help='Label shown in Odoo, e.g. "Fix payslip total"')
    platform = fields.Selection(PLATFORMS, required=True, default='android', index=True)
    runtime_build = fields.Integer(
        string='Native Build', required=True, index=True, aggregator=None,
        help="Android versionCode / iOS build number the bundle was compiled against. "
             "It is only sent to devices running exactly this build.")
    app_version = fields.Char(
        string='Store Version', compute='_compute_app_version', store=True, readonly=False,
        help="For display only. Filled from Mobile App Versions when the build is listed there.")
    bundle_version = fields.Integer(
        string='Bundle Version', copy=False, aggregator=None,
        help="Goes up by 1 for each bundle of the same platform and native build. Leave 0 for automatic.")
    bundle_file = fields.Binary(string='Bundle (zip)', required=True, attachment=True, copy=True)
    bundle_filename = fields.Char()
    sha256 = fields.Char(string='SHA-256', compute='_compute_file_info', store=True)
    size_bytes = fields.Integer(string='Size (bytes)', compute='_compute_file_info', store=True, aggregator=None)
    release_notes = fields.Text(help="Optional, one change per line.")
    mandatory = fields.Boolean(help="The app restarts right after the download, instead of on the next launch.")
    rollout_percent = fields.Integer(string='Rollout %', default=100, aggregator=None,
                                     help="Share of devices that receive the bundle.")
    state = fields.Selection(
        [('draft', 'Draft'), ('published', 'Published'), ('rolled_back', 'Rolled Back')],
        default='draft', required=True, copy=False, index=True)
    published_at = fields.Datetime(readonly=True, copy=False)
    company_ids = fields.Many2many('res.company', string='Companies',
                                   help="Empty = all companies. Otherwise only logged-in employees "
                                        "of these companies receive it.")
    event_ids = fields.One2many('mech.app.bundle.event', 'bundle_id', string='Device Reports')
    downloaded_count = fields.Integer(compute='_compute_counts', string='Downloaded')
    applied_count = fields.Integer(compute='_compute_counts', string='Applied')
    failed_count = fields.Integer(compute='_compute_counts', string='Failed')
    rolled_back_count = fields.Integer(compute='_compute_counts', string='Crashed & Restored')

    _version_uniq = models.Constraint(
        'UNIQUE(platform, runtime_build, bundle_version)',
        "This bundle version already exists for this platform and native build.")

    # ---------------- computed ---------------------------------------------------
    @api.depends('platform', 'runtime_build')
    def _compute_app_version(self):
        for bundle in self:
            release = self.env['mech.app.version'].sudo().with_context(active_test=False).search(
                [('platform', '=', bundle.platform), ('build_number', '=', bundle.runtime_build)], limit=1)
            bundle.app_version = release.version_name or bundle.app_version

    @api.depends('bundle_file')
    def _compute_file_info(self):
        for bundle in self:
            content = bundle.bundle_file.content if bundle.bundle_file else b''
            bundle.sha256 = hashlib.sha256(content).hexdigest() if content else False
            bundle.size_bytes = len(content)

    @api.depends('event_ids.status')
    def _compute_counts(self):
        counts = {}
        if self.ids:
            for bundle, status, count in self.env['mech.app.bundle.event']._read_group(
                    [('bundle_id', 'in', self.ids)], ['bundle_id', 'status'], ['__count']):
                counts[bundle.id, status] = count
        for bundle in self:
            for status in ('downloaded', 'applied', 'failed', 'rolled_back'):
                bundle['%s_count' % status] = counts.get((bundle.id, status), 0)

    # ---------------- rules ------------------------------------------------------
    @api.constrains('runtime_build', 'bundle_version', 'rollout_percent')
    def _check_numbers(self):
        for bundle in self:
            if bundle.runtime_build <= 0:
                raise ValidationError(_("The native build number must be greater than 0."))
            if bundle.bundle_version <= 0:
                raise ValidationError(_("The bundle version must be greater than 0."))
            if not 0 <= bundle.rollout_percent <= 100:
                raise ValidationError(_("Rollout must be between 0 and 100."))

    @api.constrains('bundle_file', 'platform')
    def _check_file(self):
        for bundle in self:
            if not bundle.bundle_file:
                raise ValidationError(_("Upload the bundle zip."))
            check_bundle_zip(bundle.bundle_file.content, bundle.platform)

    def _next_version(self, platform, runtime_build):
        last = self.sudo().search([('platform', '=', platform), ('runtime_build', '=', runtime_build)],
                                  order='bundle_version desc', limit=1)
        return last.bundle_version + 1

    @api.model_create_multi
    def create(self, vals_list):
        records = self.browse()
        for vals in vals_list:                  # one by one: each takes the next version number
            if vals.get('state', 'draft') != 'draft':
                raise UserError(_("A new bundle starts as draft. Use the Publish button."))
            if not vals.get('bundle_version'):
                platform = vals.get('platform') or self.default_get(['platform']).get('platform')
                vals = dict(vals, bundle_version=self._next_version(platform, vals.get('runtime_build')))
            records += super().create([vals])
        return records

    def write(self, vals):
        for bundle in self:
            if bundle.state != 'draft':
                changed = [f for f in LOCKED_FIELDS & set(vals)
                           if f == 'bundle_file' or vals[f] != bundle[f]]
                if changed:
                    raise UserError(_("A published bundle can't be changed. Create a new bundle instead."))
            if 'state' in vals and vals['state'] != bundle.state \
                    and (bundle.state, vals['state']) not in TRANSITIONS:
                raise UserError(_("Only Draft > Published > Rolled Back is possible."))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_only_drafts(self):
        if any(bundle.state != 'draft' for bundle in self):
            raise UserError(_("Devices may have this bundle. Roll it back instead of deleting it."))

    # ---------------- buttons ------------------------------------------------------
    def action_publish(self):
        for bundle in self.filtered(lambda b: b.state == 'draft'):
            newer = self.sudo().search([
                ('platform', '=', bundle.platform), ('runtime_build', '=', bundle.runtime_build),
                ('state', '!=', 'draft'), ('bundle_version', '>', bundle.bundle_version)], limit=1)
            if newer:
                raise UserError(_("Bundle version %s was already published for this build, so devices would "
                                  "never receive this one. Duplicate it to get a new version.",
                                  newer.bundle_version))
            bundle.write({'state': 'published', 'published_at': fields.Datetime.now()})
        return True

    def action_rollback(self):
        self.filtered(lambda b: b.state == 'published').write({'state': 'rolled_back'})
        return True

    def action_view_events(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('mech_app_ota.action_mech_app_bundle_event')
        action['domain'] = [('bundle_id', '=', self.id)]
        status = self.env.context.get('event_status')
        if status:
            action['domain'].append(('status', '=', status))
        return action

    # ---------------- which bundle does a device get -------------------------------
    def _in_rollout(self, device_id):
        self.ensure_one()
        if self.rollout_percent >= 100:
            return True
        if not device_id:
            return False
        digest = hashlib.sha256(f"{device_id}{self.id}".encode()).hexdigest()
        return int(digest[:8], 16) % 100 < self.rollout_percent

    @api.model
    def _blocked_for(self, device_id):
        """Bundles this device crashed with, or could not install MAX_FAILURES times."""
        if not device_id:
            return self.browse()
        events = self.env['mech.app.bundle.event'].sudo().search([
            ('device_id', '=', device_id), '|', ('status', '=', 'rolled_back'),
            '&', ('status', '=', 'failed'), ('report_count', '>=', MAX_FAILURES)])
        return events.bundle_id

    @api.model
    def _resolve(self, platform, build, current=0, device_id='', company=None):
        """(action, bundle) for a device: 'update' + bundle, 'reset' or 'none'."""
        Bundle = self.sudo()
        domain = [('platform', '=', platform), ('runtime_build', '=', build)]
        company_domain = [('company_ids', '=', False)]
        if company:
            company_domain = ['|', ('company_ids', '=', False), ('company_ids', 'in', company.ids)]
        blocked = Bundle._blocked_for(device_id)
        candidates = Bundle.search(domain + [('state', '=', 'published')] + company_domain,
                                   order='bundle_version desc')
        best = next((b for b in candidates if b not in blocked and b._in_rollout(device_id)), Bundle.browse())
        if best and best.bundle_version > current:
            return 'update', best
        if current:
            running = Bundle.search(domain + [('bundle_version', '=', current)], limit=1)
            if not running or running.state != 'published' or running in blocked:
                return ('update', best) if best else ('reset', Bundle.browse())
        return 'none', Bundle.browse()

    def _to_api(self, base_url):
        self.ensure_one()
        return {
            'id': self.id,
            'bundleVersion': self.bundle_version,
            'runtimeBuild': self.runtime_build,
            'url': '%s/api/mech/app/ota/download/%d' % (base_url.rstrip('/'), self.id),
            'sha256': self.sha256,
            'sizeBytes': self.size_bytes,
            'mandatory': self.mandatory,
            'releaseNotes': self.release_notes or None,
        }

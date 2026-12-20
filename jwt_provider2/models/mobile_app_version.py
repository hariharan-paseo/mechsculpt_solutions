# -*- coding: utf-8 -*-
"""
Mobile app releases (version control).

HR / admin adds one record per store release (Employees > Configuration > Mobile App Versions).
The app calls GET /api/mech/app/version with its platform, version and build, and learns
whether a newer build exists and whether the update is mandatory.
"""
import re

from odoo import api, fields, models, _
from odoo.exceptions import ValidationError

PLATFORMS = [('android', 'Android'), ('ios', 'iOS')]
VERSION_RE = re.compile(r'^\d+(\.\d+){0,3}$')     # 1, 1.4, 1.4.2, 1.4.2.7


def version_key(version):
    '''"1.10.2" -> (1, 10, 2, 0) so versions compare as numbers, not text.'''
    parts = [int(p) for p in str(version or '0').split('.') if p.isdigit()]
    return tuple((parts + [0, 0, 0, 0])[:4])


class MechAppVersion(models.Model):
    _name = 'mech.app.version'
    _description = 'Mobile App Version'
    _order = 'platform, build_number desc, id desc'

    name = fields.Char(compute='_compute_name', store=True)
    platform = fields.Selection(PLATFORMS, required=True, default='android', index=True)
    version_name = fields.Char(string='Version', required=True,
                               help="Version shown in the store, e.g. 1.4.2")
    build_number = fields.Integer(string='Build Number', required=True,
                                  help="Android versionCode / iOS build number. Must grow with every release.")
    release_date = fields.Date(default=fields.Date.context_today, required=True)
    release_notes = fields.Text(string="What's New",
                                help="Shown to the user in the update dialog. One change per line.")
    force_update = fields.Boolean(
        string='Mandatory Update',
        help="Users on an older build must update before they can continue to use the app.")
    min_supported_build = fields.Integer(
        string='Minimum Supported Build',
        help="Builds below this number must update (even if this release is not mandatory). "
             "0 = no minimum.")
    store_url = fields.Char(string='Store URL',
                            help="Play Store / App Store link. The app opens it on Update.")
    published = fields.Boolean(
        default=False, index=True,
        help="Only published versions are sent to the app. Publish once the build is live in the store.")
    active = fields.Boolean(default=True)
    note = fields.Text(string='Internal Note')
    employee_count = fields.Integer(compute='_compute_employee_count', string='Employees on this build')

    _platform_build_uniq = models.Constraint(
        'UNIQUE(platform, build_number)',
        "Each build number can be used only once per platform.",
    )

    @api.depends('platform', 'version_name', 'build_number')
    def _compute_name(self):
        labels = dict(PLATFORMS)
        for rec in self:
            rec.name = '%s %s (%s)' % (labels.get(rec.platform, ''), rec.version_name or '', rec.build_number or 0)

    def _compute_employee_count(self):
        Employee = self.env['hr.employee'].sudo()
        for rec in self:
            rec.employee_count = Employee.search_count([
                ('mobile_app_platform', '=', rec.platform),
                ('mobile_app_build', '=', rec.build_number),
            ]) if rec.build_number else 0

    @api.constrains('version_name', 'build_number', 'min_supported_build')
    def _check_values(self):
        for rec in self:
            if not VERSION_RE.match((rec.version_name or '').strip()):
                raise ValidationError(_("Version must look like 1.4.2 (numbers and dots only)."))
            if rec.build_number <= 0:
                raise ValidationError(_("Build number must be greater than 0."))
            if rec.min_supported_build < 0 or rec.min_supported_build > rec.build_number:
                raise ValidationError(_("Minimum supported build must be between 0 and this build number."))

    @api.model
    def _latest(self, platform):
        return self.sudo().search([('platform', '=', platform), ('published', '=', True)],
                                  order='build_number desc', limit=1)

    @api.model
    def _latest_store_url(self, platform):
        '''Store link of the newest published release (highest version, then build) that has one.'''
        releases = self.sudo().search([('platform', '=', platform), ('published', '=', True),
                                       ('store_url', '!=', False)])
        best = max(releases, key=lambda r: (version_key(r.version_name), r.build_number), default=None)
        return (best.store_url or '').strip() if best else ''

    @api.model
    def _update_info(self, platform, build=None, version=None):
        '''
        What the app needs to decide on an update dialog.

        The app's build is compared when it is sent, else its version text.
        '''
        latest = self._latest(platform)
        if not latest:
            return {'latest': None, 'updateAvailable': False, 'forceUpdate': False, 'current': None}

        if build:
            is_older = lambda rec: build < rec.build_number
            below_min = lambda rec: rec.min_supported_build and build < rec.min_supported_build
        else:
            is_older = lambda rec: version_key(version) < version_key(rec.version_name)
            below_min = lambda rec: False

        newer = self.sudo().search([('platform', '=', platform), ('published', '=', True)],
                                   order='build_number desc').filtered(is_older)
        update_available = bool(newer)
        # mandatory when any newer release is mandatory, or this build is below the latest minimum
        force = bool(update_available and (any(newer.mapped('force_update')) or below_min(latest)))

        current = self.sudo().search([('platform', '=', platform), ('build_number', '=', build)], limit=1) \
            if build else self.browse()
        return {
            'latest': latest._api_data(),
            'updateAvailable': update_available,
            'forceUpdate': force,
            # all changes the user is missing, newest first
            'changes': [rec._api_data() for rec in newer],
            'current': current._api_data() if current else None,
        }

    def _api_data(self):
        self.ensure_one()
        return {
            'id': self.id,
            'platform': self.platform,
            'version': self.version_name,
            'buildNumber': self.build_number,
            'releaseDate': self.release_date.isoformat() if self.release_date else None,
            'releaseNotes': self.release_notes or None,
            'forceUpdate': self.force_update,
            'minSupportedBuild': self.min_supported_build or None,
            'storeUrl': self.store_url or None,
        }

    def action_view_employees(self):
        self.ensure_one()
        return {
            'name': _('Employees on %s', self.name),
            'type': 'ir.actions.act_window',
            'res_model': 'hr.employee',
            'view_mode': 'list,form',
            'domain': [('mobile_app_platform', '=', self.platform), ('mobile_app_build', '=', self.build_number)],
        }


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    # Filled by GET /api/mech/app/version when the app sends its access token,
    # so HR can see who still runs an old build.
    mobile_app_platform = fields.Selection(PLATFORMS, string='App Platform', readonly=True,
                                           groups='hr.group_hr_user')
    mobile_app_version = fields.Char(string='App Version', readonly=True, groups='hr.group_hr_user')
    mobile_app_build = fields.Integer(string='App Build', readonly=True, groups='hr.group_hr_user')
    mobile_app_last_seen = fields.Datetime(string='App Last Seen', readonly=True, groups='hr.group_hr_user')

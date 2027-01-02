# -*- coding: utf-8 -*-
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

# Work locations offered as job number types, in every company.
JOB_NUMBER_TYPES = [
    ('Onsite', 'onsite'),
    ('Home', 'home'),
    ('Office', 'office'),
    ('Home and Office', 'other'),
]


class HrWorkLocation(models.Model):
    _inherit = 'hr.work.location'

    location_type = fields.Selection(
        selection_add=[('onsite', 'Onsite')], ondelete={'onsite': 'set other'})

    @api.model
    def _get_onsite_location(self, company):
        """The Onsite location of ``company``; the first one created if there
        are several, an empty recordset if there is none."""
        return self.sudo().search([
            ('company_id', '=', company.id),
            ('location_type', '=', 'onsite'),
            ('name', '=ilike', 'onsite'),
        ], order='id', limit=1)

    @api.model
    def _create_job_number_types(self, companies=None):
        """Create the job number types that ``companies`` (all by default) do
        not have yet. Called on install, on upgrade and for a new company."""
        Location = self.sudo()
        companies = companies or self.env['res.company'].sudo().search([])
        for company in companies:
            for name, location_type in JOB_NUMBER_TYPES:
                location = Location.search([
                    ('company_id', '=', company.id), ('name', '=ilike', name),
                ], order='id', limit=1)
                if not location:
                    Location.create({
                        'name': name,
                        'location_type': location_type,
                        'company_id': company.id,
                        'address_id': company.partner_id.id,
                    })
                elif location_type == 'onsite' and not self._get_onsite_location(company):
                    location.location_type = 'onsite'

    default_job_number_id = fields.Many2one(
        'account.analytic.account', string='Default Job Number', copy=False, ondelete='set null',
        domain="[('job_number_type', 'in', [id]), ('company_id', '=', company_id), ('state', '=', 'draft')]",
        help="Shown first and preselected in the mobile app when job numbers are listed for this "
             "work location. Choose an open job number that has this work location as Job Number Type.")

    @api.constrains('default_job_number_id', 'company_id')
    def _check_default_job_number(self):
        for location in self.sudo():
            job = location.default_job_number_id
            if not job:
                continue
            if job.company_id and job.company_id != location.company_id:
                raise ValidationError(_(
                    "The default job number of %(location)s must belong to %(company)s.",
                    location=location.name, company=location.company_id.name))
            if location not in job.job_number_type:
                raise ValidationError(_(
                    "Job number %(job)s does not have %(location)s as Job Number Type.",
                    job=job.name, location=location.name))

# -*- coding: utf-8 -*-
from odoo import api, fields, models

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

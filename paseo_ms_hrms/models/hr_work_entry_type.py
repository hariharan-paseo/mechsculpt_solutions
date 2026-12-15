# -*- coding: utf-8 -*-
from odoo import api, fields, models


class HrWorkEntryType(models.Model):
    _inherit = 'hr.work.entry.type'

    hrms_document_required = fields.Boolean(
        string='Supporting Document Mandatory', tracking=True,
        help="The time off request cannot be submitted/approved without an attachment "
             "(e.g. medical receipt for medical leave).")

    @api.onchange('hrms_document_required')
    def _onchange_hrms_document_required(self):
        if self.hrms_document_required:
            self.support_document = True

# -*- coding: utf-8 -*-
from odoo import api, models, fields, _
from odoo.exceptions import ValidationError


class HrLeave(models.Model):
    _inherit = 'hr.leave'

    supporting_document_ids = fields.Many2many('ir.attachment', 'hrms_leave_attachment_rel', 'leave_id', 'attachment_id',
                                               string='Supporting Documents', attachment=True,
                                               help="Attach supporting documents (e.g. medical receipt) here. "
                                                    "If the leave type requires a supporting document, "
                                                    "the leave request cannot be submitted/approved without it.")

    def _hrms_check_required_document(self):
        for leave in self:
            if leave.work_entry_type_support_document and leave.supported_attachment_ids_count < 1:
                raise ValidationError(_(
                    "%(type)s requires a supporting document (e.g. medical receipt). "
                    "Please attach it before submitting.", type=leave.work_entry_type_id.name))

    @api.model_create_multi
    def create(self, vals_list):
        leaves = super().create(vals_list)
        leaves._hrms_check_required_document()
        return leaves

    def action_approve(self, check_state=True):
        self._hrms_check_required_document()
        return super().action_approve(check_state=check_state)

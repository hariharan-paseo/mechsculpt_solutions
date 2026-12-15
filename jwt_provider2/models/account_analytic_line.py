# -*- coding: utf-8 -*-
from odoo import fields, models


class AccountAnalyticLine(models.Model):
    _inherit = 'account.analytic.line'

    # timesheet_type comes from paseo_ms_hrms (regular / overtime).
    # Permission and break timesheets are created when HR approves a mobile app request.
    timesheet_type = fields.Selection(
        selection_add=[('permission', 'Permission'), ('break', 'Break')],
        ondelete={'permission': 'set default', 'break': 'set default'})

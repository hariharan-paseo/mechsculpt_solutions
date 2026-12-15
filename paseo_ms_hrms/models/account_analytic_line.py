# -*- coding: utf-8 -*-
from odoo import api, fields, models, _


class AccountAnalyticLine(models.Model):
    _inherit = 'account.analytic.line'

    timesheet_type = fields.Selection(string='Type', selection=[('regular', 'Regular'), ('overtime', 'OT')], default='regular', required=True, tracking=True)
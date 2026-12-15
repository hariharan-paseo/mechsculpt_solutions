# -*- coding: utf-8 -*-
from odoo import fields, models

from .daily_purchase import APPROVER_PARAM, _approver_domain


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    daily_purchase_approver_id = fields.Many2one(
        'res.users',
        string='Approver',
        config_parameter=APPROVER_PARAM,
        domain=lambda self: _approver_domain(self),
        help="Default approver proposed on every new Daily Purchase.",
    )

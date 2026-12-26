# -*- coding: utf-8 -*-
# Part of Paseo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models, api

class ResPartner(models.Model):
    _inherit = 'res.partner'

    gst_status = fields.Selection([
        ('GST', 'GST'),
        ('NONGST', 'NONGST')], string='GST-Status', store=True)

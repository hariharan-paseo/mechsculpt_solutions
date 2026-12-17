# -*- coding: utf-8 -*-
from odoo import models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    def action_open_mobile_ota_bundles(self):
        return self.env['ir.actions.act_window']._for_xml_id('mech_app_ota.action_mech_app_bundle')

# -*- coding: utf-8 -*-
# Part of Paseo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class SaleCustomerPoWizard(models.TransientModel):
    _name = 'sale.customer.po.wizard'
    _description = 'Customer PO Number on Sale Confirmation'

    order_id = fields.Many2one('sale.order', string='Sale Order', required=True, ondelete='cascade')
    customer_po_number = fields.Char(
        string='Customer PO Number',
        required=True,
        default='To be confirm in mail',
    )

    def action_confirm_order(self):
        self.ensure_one()
        self.order_id.customer_po_number = self.customer_po_number
        return self.order_id.action_confirm()

# -*- coding: utf-8 -*-
from odoo import api, fields, models

# Vendor master (res.partner.gst_status) -> purchase order value
PARTNER_GST_MAP = {
    'GST': 'gst',
    'NONGST': 'non_gst',
}


class PurchaseOrder(models.Model):
    _inherit = 'purchase.order'

    partner_ref = fields.Char(string='Invoice Number')

    gst_status = fields.Selection(
        [
            ('gst', 'GST'),
            ('non_gst', 'Non-GST'),
        ],
        string='GST Status',
        compute='_compute_gst_status',
        store=True,
        readonly=False,
        precompute=True,
        tracking=True,
    )
    purchase_person_id = fields.Many2one(
        'hr.employee',
        string='Purchase Person',
        default=lambda self: self.env.user.employee_id,
        domain="['|', ('company_id', '=', False), ('company_id', '=', company_id)]",
        check_company=True,
        tracking=True,
        index='btree_not_null',
        help='Employee responsible for this purchase (from the employee master).',
    )
    expense_category_id = fields.Many2one(
        'product.product',
        string='Expense Category',
        domain="[('can_be_expensed', '=', True), '|', ('company_id', '=', False), ('company_id', '=', company_id)]",
        check_company=True,
        tracking=True,
        index=True,
    )

    @api.depends('partner_id')
    def _compute_gst_status(self):
        """Fill from the vendor's GST Status; stays editable on the order."""
        for order in self:
            partner = order.partner_id.commercial_partner_id or order.partner_id
            order.gst_status = PARTNER_GST_MAP.get(partner.gst_status) or False

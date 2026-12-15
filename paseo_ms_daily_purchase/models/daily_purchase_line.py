# -*- coding: utf-8 -*-
from odoo import _, api, fields, models
from odoo.exceptions import UserError


class DailyPurchaseLine(models.Model):
    _name = 'daily.purchase.line'
    _description = 'Daily Purchase Line'

    daily_purchase_id = fields.Many2one(
        'daily.purchase',
        string='Daily Purchase',
        ondelete='cascade',
        index=True,
    )
    # Same naming / purpose as sale_sequence_number, purchase_sequence_number,
    # etc. in paseo_ms_line_seq_number. That module only covers core models
    # (sale/purchase/account/stock/mrp lines) and exposes no mixin, so the
    # compute for this custom model has to live here.
    daily_purchase_sequence_number = fields.Integer(
        string='No.',
        compute='_compute_daily_purchase_sequence_number',
        help="Running row number inside the purchase list.",
    )
    product_id = fields.Many2one(
        'product.product',
        string='Product',
        domain=[('purchase_ok', '=', True)],
    )
    # Filled from the product, but the user can still edit it.
    description = fields.Text(
        string='Description',
        required=True,
        compute='_compute_description',
        store=True,
        readonly=False,
        precompute=True,
    )
    size = fields.Char(string='Size')
    qty = fields.Float(string='Purchase Qty')
    # Filled from the product, but the user can still change it.
    uom_id = fields.Many2one(
        'uom.uom',
        string='UoM',
        compute='_compute_uom_id',
        store=True,
        readonly=False,
        precompute=True,
    )
    analytic_account_id = fields.Many2one(
        'account.analytic.account',
        string='Project No',
        required=True,
    )
    requested_by = fields.Many2one(
        'hr.employee',
        string='Requested By',
    )
    supplier_id = fields.Many2one(
        'res.partner',
        string='Supplier Name',
        domain=[('supplier_rank', '>', 0)],
    )

    # Live stock of the product (in the product's UoM) for the company of the
    # daily purchase. Not stored, so it always shows the current quantity.
    onhand_qty = fields.Float(
        string='On Hand Qty',
        compute='_compute_onhand_qty',
        digits='Product Unit',
    )

    @api.depends('product_id', 'daily_purchase_id.company_id')
    def _compute_onhand_qty(self):
        for line in self:
            product = line.product_id
            if not product:
                line.onhand_qty = 0.0
                continue
            company = line.daily_purchase_id.company_id or self.env.company
            # sudo so users without stock rights can still see the quantity
            line.onhand_qty = product.sudo().with_company(company).qty_available

    @api.depends('daily_purchase_id', 'daily_purchase_id.purchase_line_ids')
    def _compute_daily_purchase_sequence_number(self):
        """Number the rows 1, 2, 3 ... in the order they appear on the parent."""
        self.daily_purchase_sequence_number = 0
        for parent in self.mapped('daily_purchase_id'):
            for index, line in enumerate(parent.purchase_line_ids, start=1):
                line.daily_purchase_sequence_number = index
        for line in self:
            if not line.daily_purchase_id:
                line.daily_purchase_sequence_number = 1

    @api.depends('product_id')
    def _compute_description(self):
        for line in self:
            product = line.product_id
            if product:
                # Product's purchase description, else the product name.
                line.description = product.description_purchase or product.display_name
            else:
                # Keep whatever the user typed.
                line.description = line.description

    @api.depends('product_id')
    def _compute_uom_id(self):
        for line in self:
            if line.product_id:
                line.uom_id = line.product_id.uom_id
            else:
                line.uom_id = line.uom_id

    # ------------------------------------------------------------------
    # Lock lines of approved daily purchases
    # ------------------------------------------------------------------
    def _check_parent_not_approved(self, parents):
        approved = parents.filtered(lambda p: p.status == 'approved')
        if approved:
            raise UserError(_(
                "Lines of an approved daily purchase cannot be changed: %(refs)s\n"
                "Set it back to Draft first.",
                refs=', '.join(approved.mapped('name')),
            ))

    @api.model_create_multi
    def create(self, vals_list):
        parent_ids = {vals['daily_purchase_id'] for vals in vals_list if vals.get('daily_purchase_id')}
        self._check_parent_not_approved(self.env['daily.purchase'].browse(parent_ids))
        return super().create(vals_list)

    def write(self, vals):
        parents = self.daily_purchase_id
        if vals.get('daily_purchase_id'):
            parents |= self.env['daily.purchase'].browse(vals['daily_purchase_id'])
        self._check_parent_not_approved(parents)
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_approved_parent(self):
        self._check_parent_not_approved(self.daily_purchase_id)

# -*- coding: utf-8 -*-
from odoo import models, fields, _
from odoo.exceptions import UserError
from .job_number_tools import job_number_enforced


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    job_number_plan_id = fields.Many2one(
        related='company_id.job_number_plan_id', string='Job Number Plan',
    )
    job_number_id = fields.Many2one(
        'account.analytic.account', string='Job Number',
        copy=True, tracking=True, index='btree_not_null',
        domain="[('plan_id', '=', job_number_plan_id), ('state', '=', 'draft')]",
        check_company=True,
    )

    def button_validate(self):
        if not job_number_enforced():
            return super().button_validate()
        for picking in self:
            if not picking.job_number_id:
                raise UserError(_(
                    "Please select a Job Number on %s before validating.",
                    picking.display_name,
                ))
        return super().button_validate()


class StockMove(models.Model):
    _inherit = 'stock.move'

    def _get_job_number_from_sale(self):
        """Find the job number of the sale order behind these moves."""
        sale = self.sale_line_id.order_id[:1]
        if not sale:
            chain = self.move_dest_ids | self.move_orig_ids
            sale = chain.sale_line_id.order_id[:1]
        return sale.job_number_id

    def _get_new_picking_values(self):
        vals = super()._get_new_picking_values()
        job = self._get_job_number_from_sale()
        if job:
            vals['job_number_id'] = job.id
        return vals

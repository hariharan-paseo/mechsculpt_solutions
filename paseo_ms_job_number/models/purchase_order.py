# -*- coding: utf-8 -*-
from odoo import models, fields, api, _
from odoo.exceptions import UserError, ValidationError
from .job_number_tools import job_number_enforced
import logging
_logger = logging.getLogger(__name__)


class JobNumberMixin(models.AbstractModel):
    _name = 'job.number.mixin'
    _description = 'Job Number Analytic Distribution Helper'

    @api.model
    def _job_plan_account_ids(self, plan):
        return set(
            self.env['account.analytic.account'].sudo()
            .search([('plan_id', '=', plan.id)]).ids
        )

    @api.model
    def _job_merge_distribution(self, distribution, job, plan_account_ids):
        result = {}
        for key, percentage in (distribution or {}).items():
            ids = {int(i) for i in key.split(',')}
            if not ids & plan_account_ids:
                result[key] = percentage
        result[str(job.id)] = 100
        return result

    @api.model
    def _job_distribution_account_ids(self, distribution):
        return {
            int(i)
            for key in (distribution or {})
            for i in key.split(',')
        }


class PurchaseOrder(models.Model):
    _inherit = 'purchase.order'

    job_number_id = fields.Many2one(
        'account.analytic.account',
        string='Job number',
        tracking=True,
        copy=False,
        index='btree_not_null',
        domain="[('plan_id.is_job_number_plan', '=', True), ('company_id', '=', company_id), ('state', '=', 'draft')]",
        help="Job number analytic account. Mandatory on purchase orders. "
             "It is applied to all order lines as analytic distribution.",
    )

    def button_confirm(self):
        # Mandatory check at confirmation, so RFQs created by automation
        # (e.g. reordering rules) can still be saved and completed by a user.
        for order in self.filtered(lambda o: job_number_enforced()):
            if not order.job_number_id:
                raise UserError(_(
                    "Please select a Job number on %s before confirming.",
                    order.display_name,
                ))
        return super().button_confirm()

    def _prepare_invoice(self):
        """Carry the job number over to the vendor bill."""
        vals = super()._prepare_invoice()
        if self.job_number_id:
            vals['job_number_id'] = self.job_number_id.id
        return vals

    def _create_picking(self):
        res = super()._create_picking()
        for order in self:
            if order.job_number_id:
                order.picking_ids.filtered(
                    lambda p: not p.job_number_id
                ).write({'job_number_id': order.job_number_id.id})
            if job_number_enforced():
                order._auto_validate_receipts()
        return res


    def _auto_validate_receipts(self):
        """Validate the order's receipts. On ANY problem the receipt is left
        untouched (not done) and the PO confirmation still succeeds."""
        self.ensure_one()
        pickings = self.picking_ids.filtered(
            lambda p: p.picking_type_code == 'incoming'
            and p.state not in ('done', 'cancel')
        )
        for picking in pickings:
            try:
                # Savepoint: everything done inside is rolled back on failure,
                # so a half-processed receipt can never remain.
                with self.env.cr.savepoint():
                    picking.action_assign()
                    for move in picking.move_ids.filtered(
                            lambda m: m.state not in ('done', 'cancel')):
                        move.quantity = move.product_uom_qty
                        move.picked = True
                    result = picking.with_context(
                        skip_immediate=True,
                        skip_backorder=True,
                        skip_sms=True,
                    ).button_validate()
                    # button_validate returns a wizard action when it needs
                    # user input (backorder, immediate transfer, ...).
                    if result is not True or picking.state != 'done':
                        raise UserError(_(
                            "Receipt %s needs manual validation.", picking.name))
            except Exception as e:  # noqa: BLE001 - deliberately broad, see below
                picking.invalidate_recordset()
                _logger.warning(
                    "Auto-validation of receipt %s (PO %s) skipped: %s",
                    picking.name, self.name, e)
                self.message_post(body=_(
                    "Receipt %(picking)s was not validated automatically: %(error)s",
                    picking=picking.name, error=str(e)))



class PurchaseOrderLine(models.Model):
    _inherit = 'purchase.order.line'

    @api.depends('order_id.job_number_id')
    def _compute_analytic_distribution(self):
        super()._compute_analytic_distribution()
        self._apply_job_number_distribution()

    def _apply_job_number_distribution(self):
        """Put the order's job account (100%) into every product line."""
        helper = self.env['job.number.mixin']
        cache = {}
        for line in self:
            job = line.order_id.job_number_id
            if line.display_type or not job:
                continue
            plan = job.sudo().plan_id
            if plan.id not in cache:
                cache[plan.id] = helper._job_plan_account_ids(plan)
            distribution = helper._job_merge_distribution(
                line.analytic_distribution, job, cache[plan.id])
            if distribution != (line.analytic_distribution or {}):
                line.analytic_distribution = distribution

    @api.constrains('analytic_distribution', 'order_id', 'display_type')
    def _check_job_number_analytic_distribution(self):
        helper = self.env['job.number.mixin']
        for line in self:
            job = line.order_id.job_number_id
            if not job or line.display_type:
                continue
            if job.id not in helper._job_distribution_account_ids(line.analytic_distribution):
                raise ValidationError(_(
                    "Analytic distribution is mandatory on all order lines of %(order)s.\n"
                    "Please add the job number %(job)s to the line '%(line)s'.",
                    order=line.order_id.name,
                    job=job.name,
                    line=line.name or line.product_id.display_name,
                ))

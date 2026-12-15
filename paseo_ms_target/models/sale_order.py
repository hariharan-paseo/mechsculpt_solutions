import logging
from datetime import timedelta

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.fields import Domain
from odoo.tools import format_date

_logger = logging.getLogger(__name__)


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    sales_employee_id = fields.Many2one(
        'hr.employee', string='Sales Person (Employee)',
        compute='_compute_sales_employee_id', store=True, readonly=False,
        index='btree_not_null', tracking=True,
        domain="[('is_crm_salesperson', '=', True), ('company_id', '=?', company_id)]",
        help='Taken from the opportunity, otherwise from the Salesperson (user).',
    )
    paseo_expired_cancel = fields.Boolean(
        string="Cancelled on Expiry", readonly=True, copy=False,
        help="Cancelled automatically because its expiration date passed.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        orders = super().create(vals_list)
        orders.opportunity_id._paseo_check_auto_lost()
        return orders

    def write(self, vals):
        res = super().write(vals)
        # an expiration date moved into the past is checked at once, not only by the daily job
        if 'validity_date' in vals or 'opportunity_id' in vals:
            self.opportunity_id._paseo_check_auto_lost()
        return res

    def action_draft(self):
        self.paseo_expired_cancel = False       # set back to quotation by hand: no longer "expired"
        return super().action_draft()

    def _paseo_today(self):
        """Today in the salesperson's time zone (the cron user has none)."""
        self.ensure_one()
        tz = self.user_id.tz or self.env.user.tz or self.env.context.get('tz') or 'UTC'
        return fields.Date.context_today(self.with_context(tz=tz))

    @api.model
    def _cron_paseo_cancel_expired_quotations(self):
        """
        Daily job: cancel quotations (draft / sent) whose expiration date is before today,
        log it in their chatter, then check their opportunities (RFQ deadline rules).
        """
        # +1 day: the per-order check uses the salesperson's time zone, which can be ahead of UTC
        limit = fields.Date.today() + timedelta(days=1)
        orders = self.sudo().search([
            ('state', 'in', ('draft', 'sent')),
            ('validity_date', '!=', False),
            ('validity_date', '<', limit),
        ])
        cancelled = self.browse()
        for order in orders:
            if order.validity_date >= order._paseo_today():
                continue
            try:
                with self.env.cr.savepoint():
                    order.message_post(
                        body=Markup('<p><strong>%s</strong></p><p>%s</p>') % (
                            _("Cancelled automatically"),
                            _("The quotation expired on %s.", format_date(order.env, order.validity_date))),
                        subtype_xmlid='mail.mt_note',
                    )
                    order.paseo_expired_cancel = True
                    order._action_cancel()
                cancelled |= order
            except Exception:
                _logger.exception("Expired quotations: could not cancel %s (id %s)", order.name, order.id)
        for lead in cancelled.opportunity_id:
            try:
                with self.env.cr.savepoint():
                    lead._paseo_check_auto_lost()
            except Exception:
                _logger.exception("Expired quotations: could not check opportunity id %s", lead.id)
        if cancelled:
            _logger.info("Expired quotations: %d cancelled", len(cancelled))


    def action_confirm(self):
        res = super().action_confirm()
        # a confirmed order wins its opportunity (won stage of the opportunity's team);
        # done after the confirmation so that a failed confirmation changes nothing
        Stage = self.env['crm.stage']
        for opportunity in self.filtered(lambda order: order.state == 'sale').opportunity_id:
            if not opportunity.active or opportunity.stage_id.is_won:
                continue
            # stages of the record's team first, then the stages shared by every team
            won_stage = Stage.search(
                Stage._get_visible_stages_domain(opportunity.team_id.ids) & Domain('is_won', '=', True))
            won_stage = (won_stage.filtered(lambda stage: opportunity.team_id in stage.team_ids) or won_stage)[:1]
            if won_stage:
                opportunity.stage_id = won_stage
        return res

    @api.depends('opportunity_id.sales_employee_id', 'user_id', 'company_id')
    def _compute_sales_employee_id(self):
        Employee = self.env['hr.employee']
        for order in self:
            employee = order.opportunity_id.sales_employee_id
            if not employee:
                current = order.sales_employee_id
                if current and order.user_id and current.sudo().user_id == order.user_id:
                    continue
                employee = Employee._paseo_get_employee_for_user(order.user_id, order.company_id)
            order.sales_employee_id = employee

    @api.onchange('sales_employee_id')
    def _onchange_sales_employee_id(self):
        for order in self:
            user = order.sales_employee_id.sudo().user_id
            if user and user != order.user_id:
                order.user_id = user

    def action_view_opportunity(self):
        self.ensure_one()
        if not self.opportunity_id:
            return False

        return {
            'name': 'Opportunity',
            'type': 'ir.actions.act_window',
            'res_model': 'crm.lead',
            'view_mode': 'form',
            'res_id': self.opportunity_id.id,
            'target': 'current',
        }
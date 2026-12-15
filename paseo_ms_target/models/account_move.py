from odoo import api, fields, models


class AccountMove(models.Model):
    _inherit = 'account.move'

    sales_employee_id = fields.Many2one(
        'hr.employee', string='Sales Person (Employee)',
        compute='_compute_sales_employee_id', store=True, readonly=False,
        index='btree_not_null', tracking=True,
        domain="[('is_crm_salesperson', '=', True), ('company_id', '=?', company_id)]",
        help='Taken from the related sales order, otherwise from the Salesperson (user).',
    )

    @api.depends('invoice_line_ids.sale_line_ids.order_id.sales_employee_id', 'invoice_user_id', 'move_type')
    def _compute_sales_employee_id(self):
        Employee = self.env['hr.employee']
        for move in self:
            if not move.is_sale_document(include_receipts=True):
                move.sales_employee_id = False
                continue
            employee = move.invoice_line_ids.sale_line_ids.order_id.sales_employee_id[:1]
            if not employee:
                current = move.sales_employee_id
                if current and move.invoice_user_id and current.sudo().user_id == move.invoice_user_id:
                    continue
                employee = Employee._paseo_get_employee_for_user(move.invoice_user_id, move.company_id)
            move.sales_employee_id = employee

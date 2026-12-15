from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    def _default_employee_target_order_field_id(self):
        return self._get_employee_target_field('sale.order')

    def _default_employee_target_invoice_field_id(self):
        return self._get_employee_target_field('account.move')

    rfq_deadline_days = fields.Integer(
        related='company_id.rfq_deadline_days', readonly=False,
        string="RFQ Deadline (Days)",
    )
    rfq_approver_id = fields.Many2one(
        related='company_id.rfq_approver_id', readonly=False,
        string="RFQ Approver",
    )

    employee_target_order_field_id = fields.Many2one(
        'ir.model.fields',
        string="Salesperson on Sales Orders",
        domain=[
            ('model', '=', 'sale.order'),
            ('ttype', '=', 'many2one'),
            ('relation', '=', 'hr.employee'),
            ('store', '=', True),
        ],
        config_parameter='sale_employee_target.order_field_id',
        default=_default_employee_target_order_field_id,
    )
    employee_target_invoice_field_id = fields.Many2one(
        'ir.model.fields',
        string="Salesperson on Invoices",
        domain=[
            ('model', '=', 'account.move'),
            ('ttype', '=', 'many2one'),
            ('relation', '=', 'hr.employee'),
            ('store', '=', True),
        ],
        config_parameter='sale_employee_target.invoice_field_id',
        default=_default_employee_target_invoice_field_id,
    )

    def _get_employee_target_field(self, model_name):
        """The employee salesperson field used today on ``model_name``, set or detected."""
        field_name = self.env['sale.employee.target']._get_salesperson_field(model_name)
        if not field_name:
            return self.env['ir.model.fields']
        return self.env['ir.model.fields']._get(model_name, field_name)

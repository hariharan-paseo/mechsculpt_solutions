from odoo import api, fields, models


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    is_crm_salesperson = fields.Boolean(
        string='CRM Sales Person',
        help='Tick to make this employee selectable as Sales Person on leads, '
             'sales orders, invoices and in the CRM dashboard.',
    )
    is_purchase_person = fields.Boolean(
        string='Purchase Person',
        help='Tick to make this employee selectable as Purchase Person on expense claims '
             'in the mobile app.',
    )
    paseo_lead_count = fields.Integer(string='Leads', compute='_compute_paseo_crm_counts')
    paseo_won_count = fields.Integer(string='Won', compute='_compute_paseo_crm_counts')

    @api.depends_context('allowed_company_ids')
    def _compute_paseo_crm_counts(self):
        """One grouped query for all the employees (not two queries per employee)."""
        ids = [employee.id for employee in self if isinstance(employee.id, int)]
        counts = {}
        if ids:
            Lead = self.env['crm.lead'].sudo().with_context(active_test=False)
            for employee, status, count in Lead._read_group([
                '|', ('company_id', '=', False), ('company_id', 'in', self.env.companies.ids),
                ('sales_employee_id', 'in', ids),
            ], ['sales_employee_id', 'won_status'], ['__count']):
                total, won = counts.get(employee.id, (0, 0))
                counts[employee.id] = (total + count, won + (count if status == 'won' else 0))
        for employee in self:
            employee.paseo_lead_count, employee.paseo_won_count = counts.get(employee.id, (0, 0))

    @api.model
    def _paseo_get_employee_for_user(self, user, company=None):
        """Return the employee linked to ``user``, preferring ``company``.

        This is the shared "user -> employee" logic used by leads, sales
        orders and invoices to fill the Sales Person (Employee) field.
        """
        if not user:
            return self.browse()
        employees = user.sudo().all_employee_ids
        if not employees:
            return self.browse()
        for preferred in (company, self.env.company):
            if preferred:
                match = employees.filtered(lambda e: e.company_id == preferred)
                if match:
                    return self.browse(match[0].id)
        return self.browse(employees[0].id)

    def action_paseo_view_leads(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._('Leads of %(employee)s', employee=self.name),
            'res_model': 'crm.lead',
            'view_mode': 'list,kanban,form',
            'views': [(False, 'list'), (False, 'kanban'), (False, 'form')],
            'domain': [('sales_employee_id', '=', self.id)],
            'context': {'active_test': False, 'default_sales_employee_id': self.id},
        }


class HrEmployeePublic(models.Model):
    _inherit = 'hr.employee.public'

    # Exposed publicly so that non-HR users (salespersons) can search on it.
    is_crm_salesperson = fields.Boolean(readonly=True)
    is_purchase_person = fields.Boolean(readonly=True)

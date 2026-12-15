from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """The main company of a target must be one of its companies (preferably the
    salesperson's). Older targets kept the company the user was logged into."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    targets = env['sale.employee.target'].with_context(active_test=False).search([])
    for target in targets:
        if target.company_ids and target.company_id not in target.company_ids:
            employee_company = target.employee_id.company_id
            company = employee_company if employee_company in target.company_ids else target.company_ids[:1]
            # plain SQL: confirmed targets are locked for the ORM, and nothing else changes
            cr.execute("UPDATE sale_employee_target SET company_id = %s WHERE id = %s", (company.id, target.id))
            cr.execute("UPDATE sale_employee_target_line SET company_id = %s WHERE target_id = %s",
                       (company.id, target.id))

# -*- coding: utf-8 -*-
{
    'name': 'Mechsculpt Job Number',
    'author': 'Paseo',
    'summary': 'Track all income and expenses under a single entity: the Job Number',
    'category': 'Account',
    'version': '20.0.2.0.0',
    'website': 'https://paseo.org.in/',
    'description': """Customisation

2.0.0
-----
* Job Number Dashboard: income, cost and gross margin of every job number,
  with year / quarter / month filters, a single-company selector and
  drill-down to invoices, bills, expenses, timesheets, sales orders,
  purchase orders and receipts. XML + SCSS only, no custom JavaScript.
* Access levels: Own Job Numbers / All Job Numbers (res.groups.privilege).
* Responsible user on the job number, set from the sales order salesperson.
""",
    'depends': [
        'base', 'analytic', 'account', 'purchase_stock', 'accountant',
        'sale_management', 'stock', 'project', 'hr', 'hr_expense',
        'hr_timesheet', 'sale_project', 'sale_timesheet',
    ],
    'data': [
        'security/job_number_security.xml',
        'report/job_card_report.xml',
        'report/job_card_template.xml',
        'views/res_company_views.xml',
        'views/account_analytic_plan.xml',
        'views/sale_order_views.xml',
        'views/account_move_views.xml',
        'views/stock_picking_views.xml',
        'views/hr_expense_views.xml',
        'views/purchase_order_views.xml',
        'views/job_number_dashboard_views.xml',
        'views/account_analytic_account_views.xml',
        'security/ir.access.csv',
    ],
    'assets': {
        'web.assets_backend': [
            'paseo_ms_job_number/static/src/scss/job_number.scss',
        ],
    },
    'license': 'LGPL-3',
    'installable': True,
    'application': True,
    'auto_install': False,
}

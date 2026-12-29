# -*- coding: utf-8 -*-
{
    'name': 'Mechsculpt Purchase Expense Category',
    'author': 'Paseo',
    'summary': 'GST status, expense category on purchase orders and Expense Purchase Excel report',
    'category': 'Inventory/Purchase',
    'version': '20.0.1.5.4',
    'website': 'https://paseo.org.in/',
    'description': """
Purchase Expense Category
=========================
* GST / Non-GST status on the purchase order, filled from the vendor's GST Status (editable)
* Expense category on the purchase order, chosen from Expenses > Configuration > Expense Categories
* Vendor Reference relabelled as Invoice Number
* Expenses > Reporting > Expense Purchase Report: Excel register of purchases and/or
  expenses by company, year / quarter / custom dates, creator and expense category
    """,
    'depends': ['purchase', 'purchase_stock', 'hr', 'hr_expense', 'paseo_ms_account', 'paseo_ms_job_number', 'paseo_ms_expense'],
    'data': [
        'security/ir.access.csv',
        'views/purchase_order_views.xml',
        'wizard/expense_purchase_report_wizard_views.xml',
    ],
    'external_dependencies': {'python': ['xlsxwriter']},
    'license': 'LGPL-3',
    'installable': True,
    'application': False,
    'auto_install': False,
}

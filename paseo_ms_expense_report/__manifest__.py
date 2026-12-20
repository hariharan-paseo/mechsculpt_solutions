{
    'name': 'Paseo MS Expense Report',
    'author': 'Paseo',
    'version': '20.0.1.0.0',
    'category': 'Human Resources/Expenses',
    'summary': 'Excel expense & withholding tax (PPh) ledger from Expenses > Reporting',
    'description': """
Adds Expenses > Reporting > Expense Tax Report. A popup wizard filters expenses by
company, period, cost classification, creator, employee and job number (analytic
account) and downloads an Excel ledger with company header (logo, name, address).
A second button downloads the blank template (table only).
    """,
    'depends': ['hr_expense', 'analytic'],
    'data': [
        'security/ir.access.csv',
        'views/paseo_ms_expense_report_wizard_views.xml',
        'views/sale_expense_report_wizard_views.xml',
    ],
    'external_dependencies': {'python': ['xlsxwriter']},
    'license': 'LGPL-3',
    'installable': True,
    'application': False,
}

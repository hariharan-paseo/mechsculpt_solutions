{
    'name': 'Odoo 19 to Odoo 20 Migration',
    'version': '20.0.2.17.0',
    'category': 'Tools',
    'summary': 'Migrate chart of accounts, journals, contacts, products, employees, expenses, sales and purchase from Odoo 19 into Odoo 20',
    'description': """
One neat screen to connect to an Odoo 19 database (URL, database, API key),
pick the company and a date range (month by month) and migrate:
 * Chart of Accounts (GL) and Journals (run these first per company)
 * Contacts, Products, Employees and Expense Categories
 * Expenses for a selected date range
 * Sale orders with deliveries, invoices and payments
 * Purchase orders with receipts, bills and payments
Runs in the background in batches of 50, with progress and a per-record log.
Re-runnable: an Odoo 19 -> Odoo 20 ID mapping prevents duplicates.
""",
    'depends': ['base', 'product', 'uom', 'account', 'stock', 'sale', 'sale_stock', 'hr', 'hr_expense'],
    'data': [
        'security/ir.access.csv',
        'data/ir_cron.xml',
        'views/migration_views.xml',
        'views/migration_check_views.xml',
    ],
    'external_dependencies': {'python': ['requests']},
    'application': True,
    'author': 'Migration',
    'license': 'LGPL-3',
}

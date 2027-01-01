{
    'name': 'Odoo 14 to Odoo 20 Migration',
    'version': '20.0.1.4.0',
    'category': 'Tools',
    'summary': 'Migrate contacts, products, sales, deliveries, customer invoices and payments '
               '(with attachments) from Odoo 14 into Odoo 20, multi-company, without duplicates',
    'description': 'Migrate Odoo 14 data into Odoo 20. See README.md.',
    'depends': ['base', 'product', 'uom', 'account', 'stock', 'sale', 'sale_stock'],
    'data': [
        'security/ir.access.csv',
        'data/ir_cron.xml',
        'views/migration_views.xml',
        'views/verification_views.xml',
    ],
    'application': True,
    'author': 'Migration',
    'license': 'LGPL-3',
}

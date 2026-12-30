# -*- coding: utf-8 -*-
{
    'name': 'Mechsculpt Account Customisation',
    'author': 'Paseo',
    'summary': 'Module',
    'category': 'Account',
    'version': '20.0.0.0.1',
    'website': 'https://paseo.org.in/',
    'description': """Customisation""",
    'depends': ['base', 'account','l10n_sg', 'sale','sale_stock', 'paseo_ms_line_seq_number'],
    'data': [
        'views/account_move.xml',
        'views/indian_invoice_report.xml',
        'views/statement_of_account.xml',
        'views/res_partner_views.xml',
    ],
    'license': 'LGPL-3',
    'installable': True,
    'application': False,
    'auto_install': False,
}
# -*- coding: utf-8 -*-
{
    'name': 'Mechsculpt Sale Customisation',
    'author': 'Paseo',
    'summary': 'Module',
    'category': 'Sales',
    'version': '20.0.0.4',
    'website': 'https://paseo.org.in/',
    'description': """Customisation""",
    'depends': ['base','web','sale','sale_management','paseo_ms_line_seq_number', 'account', 'html_editor'],
    'data': [
        # 'data/data.xml',
        'security/ir.access.csv',
        'wizard/sale_customer_po_wizard_views.xml',
        'reports/sale_report.xml',
        'views/sale_order.xml',
        'views/quote_without_tax.xml',

    ],
    'assets': {
        'web.assets_backend': [
            'paseo_ms_sale/static/src/js/list_html_field.js',
        ],
    },
    'license': 'LGPL-3',
    'installable': True,
    'application': False,
    'auto_install': False,
}
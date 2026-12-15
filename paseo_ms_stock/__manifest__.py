# -*- coding: utf-8 -*-
{
    'name': 'Mechsculpt Stock Customisation',
    'author': 'Paseo',
    'summary': 'Module',
    'category': 'Stock',
    'version': '20.0.0.0.0',
    'website': 'https://paseo.org.in/',
    'description': """Customisation""",
    'depends': ['base', 'sale_stock','stock', 'mail', 'paseo_ms_line_seq_number'],
    'data': [
        'data/data.xml',
        'views/stock_picking.xml',

    ],
    'license': 'LGPL-3',
    'installable': True,
    'application': False,
    'auto_install': False,
}

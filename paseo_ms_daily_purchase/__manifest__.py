# -*- coding: utf-8 -*-
{
    'name': 'Paseo MS Daily Purchase',
    'version': '20.0.1.7.0',
    'summary': 'Record and approve daily purchase requests',
    'description': """
Daily Purchase
==============
Create daily purchase sheets with purchase lines (product, description, size,
qty, UoM, project number, requested by and supplier), approve them and print
the purchasing list, either complete or one printout per job number.
    """,
    'author': 'Paseo MS',
    'category': 'Inventory/Purchase',
    'license': 'LGPL-3',
    'depends': [
        'base', 'mail', 'hr', 'analytic', 'product', 'purchase', 'stock',
        # Provides the "Display Order Line Sequence Number" group that drives
        # the visibility of the No. column on the purchase list.
        'paseo_ms_line_seq_number',
        # Adds the "state" field on analytic accounts (job numbers).
        'paseo_ms_job_number',
    ],
    'data': [
        'security/security.xml',
        'security/ir.access.csv',
        'data/ir_sequence_data.xml',
        'report/daily_purchase_report.xml',
        'views/res_company_views.xml',
        'views/res_config_settings_views.xml',
        'views/hr_employee_views.xml',
        'views/daily_purchase_views.xml',
    ],
    'application': True,
    'installable': True,
    'auto_install': False,
}

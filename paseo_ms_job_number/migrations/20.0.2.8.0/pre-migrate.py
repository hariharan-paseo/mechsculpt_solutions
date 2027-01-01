# -*- coding: utf-8 -*-
"""``job_number_type`` becomes a many2many. The former column (a selection up
to 2.6, a many2one in 2.7) is set aside here and converted in post-migrate."""
from odoo.tools import sql

TABLE = 'account_analytic_account'


def migrate(cr, version):
    if sql.column_exists(cr, TABLE, 'job_number_type'):
        sql.rename_column(cr, TABLE, 'job_number_type', 'job_number_type_old')

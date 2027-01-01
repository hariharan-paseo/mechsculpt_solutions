# -*- coding: utf-8 -*-
"""``job_number_type`` changes from a selection to a many2one: the selection
values are set aside here and converted in post-migrate."""
from odoo.tools import sql

TABLE = 'account_analytic_account'


def migrate(cr, version):
    column = sql.table_columns(cr, TABLE).get('job_number_type')
    if column and column['udt_name'] == 'varchar':
        sql.rename_column(cr, TABLE, 'job_number_type', 'job_number_type_old')

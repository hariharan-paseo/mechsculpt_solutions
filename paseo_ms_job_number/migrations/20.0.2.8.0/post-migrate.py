# -*- coding: utf-8 -*-
"""Move the former ``job_number_type`` values to the many2many, using the work
location of the job number's own company. Job numbers without a value get the
Onsite location of their company."""
from odoo import SUPERUSER_ID, api
from odoo.tools import sql

TABLE = 'account_analytic_account'
SELECTION_NAMES = {
    'onsite': 'Onsite', 'home': 'Home', 'office': 'Office', 'home_office': 'Home and Office',
}


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    Location = env['hr.work.location'].with_context(active_test=False)
    Location._create_job_number_types()
    env.flush_all()

    # {account id: (former location id or False, location name)}
    former = {}
    column = sql.table_columns(cr, TABLE).get('job_number_type_old')
    if column and column['udt_name'] == 'varchar':
        cr.execute("SELECT id, job_number_type_old FROM account_analytic_account"
                   " WHERE job_number_type_old IS NOT NULL")
        former = {id_: (False, SELECTION_NAMES.get(value)) for id_, value in cr.fetchall()}
    elif column:
        cr.execute("SELECT a.id, l.id, l.name FROM account_analytic_account a"
                   " JOIN hr_work_location l ON l.id = a.job_number_type_old")
        former = {id_: (location_id, name) for id_, location_id, name in cr.fetchall()}

    cr.execute("SELECT id, company_id FROM account_analytic_account")
    cache, rows = {}, []
    for account_id, company_id in cr.fetchall():
        company = env['res.company'].browse(company_id) if company_id else env.ref('base.main_company')
        location_id, name = former.get(account_id, (False, 'Onsite'))
        key = (company.id, location_id, name)
        if key not in cache:
            location = Location.browse(location_id)
            if (name or '').lower() == 'onsite':
                location = Location._get_onsite_location(company)
            elif not location or location.company_id != company:
                location = Location.search([
                    ('company_id', '=', company.id), ('name', '=ilike', name),
                ], order='id', limit=1) or location
            cache[key] = location.id
        if cache[key]:
            rows.append((account_id, cache[key]))
    if rows:
        cr.executemany(
            "INSERT INTO job_number_work_location_rel (analytic_account_id, work_location_id)"
            " VALUES (%s, %s) ON CONFLICT DO NOTHING", rows)
    if column:
        cr.execute("ALTER TABLE account_analytic_account DROP COLUMN job_number_type_old")
    env.invalidate_all()

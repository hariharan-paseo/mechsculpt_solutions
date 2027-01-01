# -*- coding: utf-8 -*-
"""Carry over job number types from the relation table of an earlier 2.8.0
build (``account_analytic_account_work_location_rel``). Nothing to do on a
database that never had it. The old table is left in place."""
from odoo import SUPERUSER_ID, api
from odoo.tools import sql

OLD_REL = 'account_analytic_account_work_location_rel'


def migrate(cr, version):
    if not sql.table_exists(cr, OLD_REL):
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    Location = env['hr.work.location'].with_context(active_test=False)
    Location._create_job_number_types()
    env.flush_all()

    # only job numbers that have no value in the new relation table
    cr.execute(f"SELECT o.account_id, o.location_id, a.company_id"
               f"  FROM {OLD_REL} o"
               "  JOIN account_analytic_account a ON a.id = o.account_id"
               " WHERE NOT EXISTS (SELECT 1 FROM job_number_work_location_rel n"
               "                    WHERE n.analytic_account_id = o.account_id)")
    rows = []
    for account_id, location_id, company_id in cr.fetchall():
        location = Location.browse(location_id)
        company = env['res.company'].browse(company_id) if company_id else env.ref('base.main_company')
        if location.company_id != company:
            name = location.name
            if name.lower() == 'onsite':
                own = Location._get_onsite_location(company)
            else:
                own = Location.search([('company_id', '=', company.id), ('name', '=ilike', name)],
                                      order='id', limit=1)
            location = own or location
        rows.append((account_id, location.id))
    if rows:
        cr.executemany(
            "INSERT INTO job_number_work_location_rel (analytic_account_id, work_location_id)"
            " VALUES (%s, %s) ON CONFLICT DO NOTHING", rows)
    env.invalidate_all()

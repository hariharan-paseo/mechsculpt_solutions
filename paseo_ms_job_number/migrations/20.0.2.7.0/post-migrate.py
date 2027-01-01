# -*- coding: utf-8 -*-
"""Convert the former ``job_number_type`` selection values to work locations;
job numbers without a value get Onsite, the default."""
from odoo import SUPERUSER_ID, api
from odoo.tools import sql

TABLE = 'account_analytic_account'
# selection value: (external id, name, location type)
LOCATIONS = {
    'onsite': ('paseo_ms_job_number.work_location_onsite', 'Onsite', 'other'),
    'home': ('hr.home_work_location', 'Home', 'home'),
    'office': ('hr.home_work_office', 'Office', 'office'),
    'home_office': ('paseo_ms_job_number.work_location_home_office', 'Home and Office', 'other'),
}


def _location(env, xmlid, name, location_type):
    """The work location, created again if it was deleted from the database."""
    Location = env['hr.work.location']
    return (env.ref(xmlid, raise_if_not_found=False)
            or Location.search([('name', '=ilike', name)], order='id', limit=1)
            or Location.create({
                'name': name, 'location_type': location_type,
                'company_id': env.ref('base.main_company').id,
                'address_id': env.ref('base.main_partner').id,
            }))


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    locations = {key: _location(env, *args) for key, args in LOCATIONS.items()}
    env.flush_all()
    if sql.column_exists(cr, TABLE, 'job_number_type_old'):
        for key, location in locations.items():
            cr.execute("UPDATE account_analytic_account SET job_number_type = %s"
                       " WHERE job_number_type_old = %s", (location.id, key))
        cr.execute("ALTER TABLE account_analytic_account DROP COLUMN job_number_type_old")
    cr.execute("UPDATE account_analytic_account SET job_number_type = %s"
               " WHERE job_number_type IS NULL", (locations['onsite'].id,))
    env.invalidate_all()

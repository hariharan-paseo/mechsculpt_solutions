import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """RFQ approval for the mobile app (20.0.1.15.0).

    * Opportunities that existed before the approval step count as approved.
    * The app stage (Submitted / Approved / Rejected / Lost / Quoted / Sale order) is computed.
    * RFQ deadline: new opportunities get creation date + 7 days (MechSculpt hand-off of
      7 Dec 2026). Companies still on the old default of 30 days are moved to 7; a company
      that chose another number keeps it.
    """
    cr.execute("UPDATE crm_lead SET rfq_approval_state = 'approved' WHERE rfq_approval_state IS NULL")
    env = api.Environment(cr, SUPERUSER_ID, {})
    leads = env['crm.lead'].with_context(active_test=False).search([('type', '=', 'opportunity')])
    env.add_to_compute(leads._fields['rfq_app_stage'], leads)
    leads.flush_recordset(['rfq_app_stage'])
    _logger.info("RFQ app stage computed for %d opportunities", len(leads))

    companies = env['res.company'].with_context(active_test=False).search([('rfq_deadline_days', '=', 30)])
    if companies:
        companies.write({'rfq_deadline_days': 7})
        _logger.info("RFQ deadline set to 7 days for: %s", ', '.join(companies.mapped('name')))

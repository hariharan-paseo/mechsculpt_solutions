import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """App stage "Quoted" now means a quotation exists (before: sent). Recompute the stored value."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    leads = env['crm.lead'].with_context(active_test=False).search([('order_ids', '!=', False)])
    env.add_to_compute(leads._fields['rfq_app_stage'], leads)
    leads.flush_recordset(['rfq_app_stage'])
    _logger.info("RFQ app stage recomputed for %d opportunities with quotations", len(leads))

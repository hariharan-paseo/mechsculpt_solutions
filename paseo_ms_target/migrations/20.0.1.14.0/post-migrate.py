import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """RFQ numbers are now counted per company: give every company its own sequence,
    starting after the highest RFQ number already used by that company."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    for company in env['res.company'].with_context(active_test=False).search([]):
        sequence = company._paseo_rfq_sequence()
        _logger.info("RFQ sequence of %s: next number %s", company.name, sequence.number_next_actual)

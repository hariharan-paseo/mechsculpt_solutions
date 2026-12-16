import logging

from odoo import SUPERUSER_ID, api, fields

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Deadline extension approval removed (20.0.1.16.0).

    Renew the opportunities that are stuck in Lost: marked lost automatically (RFQ deadline /
    expired quotation) although their deadline has since been moved to today or later.
    Extension requests still waiting are applied.
    """
    env = api.Environment(cr, SUPERUSER_ID, {})
    Lead = env['crm.lead'].with_context(active_test=False)
    today = fields.Date.today()

    reasons = env['crm.lost.reason']
    for xmlid in ('lost_reason_rfq_deadline_no_quotation', 'lost_reason_quotation_expired'):
        reasons |= env.ref('paseo_ms_target.%s' % xmlid, raise_if_not_found=False) or reasons.browse()
    stuck = Lead.search([('type', '=', 'opportunity'), ('active', '=', False),
                         ('lost_reason_id', 'in', reasons.ids), ('date_deadline', '>=', today)])
    stuck._paseo_rfq_renew()

    # the old columns are still there while the post-migration runs
    cr.execute("SELECT 1 FROM information_schema.columns "
               "WHERE table_name = 'crm_lead' AND column_name = 'rfq_extension_state'")
    pending = 0
    if cr.fetchone():
        cr.execute("""SELECT id, rfq_extension_deadline FROM crm_lead
                       WHERE rfq_extension_state = 'requested' AND rfq_extension_deadline >= %s""", [today])
        for lead_id, deadline in cr.fetchall():
            Lead.browse(lead_id).write({'date_deadline': deadline})
            pending += 1
    _logger.info("RFQ: %d stuck lost opportunities renewed, %d pending extensions applied",
                 len(stuck), pending)

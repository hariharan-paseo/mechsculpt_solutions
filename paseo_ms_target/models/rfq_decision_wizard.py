from odoo import _, fields, models
from odoo.exceptions import UserError


class PaseoRfqDecisionWizard(models.TransientModel):
    """Asks for a reason before rejecting an RFQ.
    The reason is shown to the employee in the mobile app (and in the push notification)."""
    _name = 'paseo.rfq.decision.wizard'
    _description = 'RFQ: rejection reason'

    lead_ids = fields.Many2many('crm.lead', string="RFQs", required=True)
    reason = fields.Text(string="Reason", required=True,
                         help="Shown to the employee in the mobile app, e.g. "
                              "\"Drawing and cylinder size missing. Add them and send it again.\"")

    def action_confirm(self):
        self.ensure_one()
        if not (self.reason or '').strip():
            raise UserError(_("Please enter the reason."))
        self.lead_ids._paseo_rfq_reject(self.reason)
        return {'type': 'ir.actions.act_window_close'}

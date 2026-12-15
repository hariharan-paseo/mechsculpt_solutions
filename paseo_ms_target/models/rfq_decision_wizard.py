from odoo import _, fields, models
from odoo.exceptions import UserError


class PaseoRfqDecisionWizard(models.TransientModel):
    """Asks for a reason before rejecting an RFQ or refusing a deadline extension.
    The reason is shown to the employee in the mobile app (and in the push notification)."""
    _name = 'paseo.rfq.decision.wizard'
    _description = 'RFQ: rejection / extension refusal reason'

    lead_ids = fields.Many2many('crm.lead', string="RFQs", required=True)
    mode = fields.Selection([
        ('reject', 'Reject RFQ'),
        ('refuse_extension', 'Refuse Deadline Extension'),
    ], required=True, default='reject')
    reason = fields.Text(string="Reason", required=True,
                         help="Shown to the employee in the mobile app, e.g. "
                              "\"Drawing and cylinder size missing. Add them and send it again.\"")

    def action_confirm(self):
        self.ensure_one()
        if not (self.reason or '').strip():
            raise UserError(_("Please enter the reason."))
        if self.mode == 'reject':
            self.lead_ids._paseo_rfq_reject(self.reason)
        else:
            self.lead_ids._paseo_rfq_refuse_extension(self.reason)
        return {'type': 'ir.actions.act_window_close'}

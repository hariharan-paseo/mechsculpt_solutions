from odoo import fields, models


class MailComposeMessage(models.TransientModel):
    _inherit = 'mail.compose.message'

    partner_cc_ids = fields.Many2many(
        comodel_name='res.partner',
        relation='mail_compose_message_res_partner_cc_rel',
        column1='wizard_id',
        column2='partner_id',
        string='Cc',
        help="Contacts put in carbon copy of this email.",
    )

    def _action_send_mail(self, *args, **kwargs):
        """Carry the composer's Cc down to mail.mail.

        The composer does not hand arbitrary values to message_post, and the
        mail.mail records are built several layers down by the notification
        machinery. Passing the value in the context is the one channel that
        survives that chain intact; mail.mail.create picks it up from there.
        """
        if len(self) == 1 and self.partner_cc_ids:
            emails = self.partner_cc_ids.filtered('email').mapped('email')
            if emails:
                composer = self.with_context(
                    paseo_composer_cc=', '.join(emails))
                return super(MailComposeMessage, composer)._action_send_mail(
                    *args, **kwargs)
        return super()._action_send_mail(*args, **kwargs)

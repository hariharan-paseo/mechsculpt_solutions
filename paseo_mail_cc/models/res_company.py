from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    default_cc_partner_ids = fields.Many2many(
        comodel_name='res.partner',
        relation='res_company_default_cc_partner_rel',
        column1='company_id',
        column2='partner_id',
        string='Default CC',
        domain="[('email', '!=', False)]",
        help="These contacts are added in copy (Cc) of every outgoing email "
             "sent by this company.",
    )

    default_cc_notifications = fields.Boolean(
        string='CC follower notifications',
        default=False,
        help="By default, chatter notifications sent to followers are NOT "
             "copied to the default CC contacts, so they only receive real "
             "documents. Tick this to copy them on notifications as well.",
    )

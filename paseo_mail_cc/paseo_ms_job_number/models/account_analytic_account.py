# -*- coding: utf-8 -*-
from odoo import models, fields, api, _


class AccountAnalyticAccount(models.Model):
    _inherit = 'account.analytic.account'

    state = fields.Selection(
        [
            ('draft', 'In use'),
            ('done', 'Done'),
        ], default="draft", string="state", copy=False)

    user_id = fields.Many2one(
        'res.users', string='Responsible', copy=False, tracking=True,
        index='btree_not_null',
        default=lambda self: self.env.user,
        help="User in charge of this job number. Users with the 'Own Job "
             "Numbers' access level only see the job numbers they are "
             "responsible for.",
    )

    def action_set_done(self):
        self.write({'state': 'done'})

    def action_set_in_use(self):
        self.write({'state': 'draft'})

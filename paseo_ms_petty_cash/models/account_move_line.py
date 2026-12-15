# -*- coding: utf-8 -*-
from odoo import api, fields, models


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    is_petty_cash_line = fields.Boolean(
        string="Petty Cash Movement", compute='_compute_is_petty_cash_line',
        search='_search_is_petty_cash_line',
        help="Journal item on the cash account of a petty cash holder.")
    petty_cash_operation = fields.Selection(related='move_id.petty_cash_operation', string="Operation")

    @api.model
    def _petty_cash_accounts(self):
        return self.env['account.journal'].sudo().with_context(active_test=False).search(
            [('is_petty_cash', '=', True)]).default_account_id

    def _compute_is_petty_cash_line(self):
        accounts = self._petty_cash_accounts()
        for line in self:
            line.is_petty_cash_line = line.account_id in accounts

    def _search_is_petty_cash_line(self, operator, value):
        if operator not in ('in', 'not in'):
            return NotImplemented
        positive = (True in value) == (operator == 'in')
        return [('account_id', 'in' if positive else 'not in', self._petty_cash_accounts().ids)]

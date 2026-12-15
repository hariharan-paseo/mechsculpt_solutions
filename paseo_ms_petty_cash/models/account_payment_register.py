# -*- coding: utf-8 -*-
from odoo import models, Command


class AccountPaymentRegister(models.TransientModel):
    _inherit = 'account.payment.register'

    def _create_payments(self):
        payments = super()._create_payments()
        # a bill paid manually with "Register Payment" from a holder journal is a petty cash vendor bill
        if self.journal_id.is_petty_cash:
            bills = self.line_ids.move_id.filtered(
                lambda m: m.move_type in ('in_invoice', 'in_refund')
                and self.journal_id not in m.petty_cash_journal_ids)
            if bills:
                bills.petty_cash_journal_ids = [Command.link(self.journal_id.id)]
        return payments

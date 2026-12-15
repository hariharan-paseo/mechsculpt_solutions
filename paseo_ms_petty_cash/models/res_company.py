# -*- coding: utf-8 -*-
from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    petty_cash_auto_approve_limit = fields.Monetary(
        string="Petty Cash Auto-Approve Up To", currency_field='currency_id',
        help="Petty cash expenses whose total is less than or equal to this amount are approved "
             "automatically on submission. 0 = every expense needs an approver.")
    petty_cash_receipt_required = fields.Boolean(
        string="Petty Cash Receipt Mandatory",
        help="A receipt / bill attachment is required before submitting a petty cash expense.")
    petty_cash_low_balance_pct = fields.Float(
        string="Petty Cash Low Balance Alert (%)", default=20.0,
        help="A holder is flagged 'Low' when the cash in hand falls below this percentage of the "
             "holder's limit (or of the net funds received when no limit is set).")
    petty_cash_auto_post = fields.Boolean(
        string="Post Petty Cash Expenses on Approval", default=True,
        help="Post the payment entry of a petty cash expense as soon as it is approved so that the "
             "holder's cash in hand is updated immediately. Otherwise the accountant posts it.")
    petty_cash_source_journal_id = fields.Many2one(
        'account.journal', string="Default 'Paid From' Journal",
        domain="[('type', 'in', ('bank', 'cash')), ('is_petty_cash', '=', False), ('company_id', '=', id), ('currency_id', 'in', (False, currency_id))]",
        help="Bank / cash journal proposed by default when sending funds to or receiving cash back from holders.")
    petty_cash_bill_auto_pay = fields.Boolean(
        string="Pay Vendor Bills from Petty Cash on Confirmation", default=True,
        help="A vendor bill with a 'Paid by Petty Cash' holder is paid from that holder's journal as soon as it "
             "is confirmed. Otherwise use the 'Pay from Petty Cash' button.")
    petty_cash_allow_user_transfer = fields.Boolean(
        string="Holders Can Transfer Between Themselves",
        help="Allow a holder (not only managers) to hand part of his own petty cash to another holder.")
    petty_cash_transfer_account_id = fields.Many2one(
        'account.account', string="Holder Transfer Account",
        domain="[('reconcile', '=', True), ('account_type', 'in', ('asset_current', 'liability_current'))]",
        help="Intermediate (reconcilable) account used for holder-to-holder transfers. Defaults to the "
             "company's Liquidity Transfer account; created automatically when none exists.")

    def _petty_cash_get_transfer_account(self):
        self.ensure_one()
        account = self.petty_cash_transfer_account_id or self.transfer_account_id
        if account:
            return account
        Account = self.env['account.account'].sudo().with_company(self)
        prefix = self.cash_account_code_prefix or self.bank_account_code_prefix or '1'
        sample = Account.search(Account._check_company_domain(self), limit=1, order='id')
        digits = len(sample.code or '') or 6
        code = Account._search_new_account_code((prefix + '9').ljust(digits, '0'))
        account = Account.create({
            'name': self.env._("Petty Cash Holder Transfers"),
            'code': code,
            'account_type': 'asset_current',
            'reconcile': True,
            'company_ids': [(6, 0, self.ids)],
        })
        self.sudo().petty_cash_transfer_account_id = account
        return account

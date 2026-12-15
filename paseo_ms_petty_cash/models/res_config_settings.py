# -*- coding: utf-8 -*-
from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    petty_cash_auto_approve_limit = fields.Monetary(
        related='company_id.petty_cash_auto_approve_limit', readonly=False, currency_field='currency_id')
    petty_cash_receipt_required = fields.Boolean(related='company_id.petty_cash_receipt_required', readonly=False)
    petty_cash_low_balance_pct = fields.Float(related='company_id.petty_cash_low_balance_pct', readonly=False)
    petty_cash_auto_post = fields.Boolean(related='company_id.petty_cash_auto_post', readonly=False)
    petty_cash_source_journal_id = fields.Many2one(related='company_id.petty_cash_source_journal_id', readonly=False)
    petty_cash_allow_user_transfer = fields.Boolean(
        related='company_id.petty_cash_allow_user_transfer', readonly=False)
    petty_cash_transfer_account_id = fields.Many2one(
        related='company_id.petty_cash_transfer_account_id', readonly=False)
    petty_cash_bill_auto_pay = fields.Boolean(related='company_id.petty_cash_bill_auto_pay', readonly=False)

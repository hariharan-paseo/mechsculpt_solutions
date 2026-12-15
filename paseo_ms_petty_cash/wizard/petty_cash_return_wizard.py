# -*- coding: utf-8 -*-
from odoo import api, fields, models, Command
from odoo.exceptions import UserError


class PettyCashReturnWizard(models.TransientModel):
    """Unused cash handed back by the holder: a standard journal entry
    (Dr bank or cash journal / Cr holder cash account)."""
    _name = 'paseo.petty.cash.return.wizard'
    _description = 'Return Petty Cash'

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    journal_id = fields.Many2one(
        'account.journal', string="Cash Holder", required=True,
        domain="[('is_petty_cash', '=', True), ('company_id', '=', company_id)]")
    balance = fields.Monetary(related='journal_id.petty_cash_balance', string="Cash In Hand")
    amount = fields.Monetary(compute='_compute_amount', store=True, readonly=False, required=True, precompute=True)
    date = fields.Date(required=True, default=fields.Date.context_today)
    dest_journal_id = fields.Many2one(
        'account.journal', string="Received In", required=True,
        default=lambda self: self.env['paseo.petty.cash.fund.wizard']._default_source_journal(),
        domain="[('type', 'in', ('bank', 'cash')), ('is_petty_cash', '=', False), ('company_id', '=', company_id), ('currency_id', 'in', (False, currency_id))]")
    reason = fields.Char(help="e.g. Month-end settlement, unused advance…")
    auto_post = fields.Boolean(string="Post immediately", default=True)

    @api.depends('journal_id')
    def _compute_amount(self):
        for wiz in self:
            wiz.amount = max(wiz.journal_id.petty_cash_balance, 0.0)

    def action_confirm(self):
        self.ensure_one()
        journal = self.journal_id
        journal._petty_cash_check_manager()
        journal._petty_cash_refresh()
        cur = journal.petty_cash_currency_id
        if cur.compare_amounts(self.amount, 0.0) <= 0:
            raise UserError(self.env._("The returned amount must be greater than zero."))
        if cur.compare_amounts(self.amount, journal.petty_cash_balance) > 0:
            raise UserError(self.env._(
                "%(name)s only holds %(bal)s; cannot return %(amt)s.",
                name=journal.name, bal=cur.format(journal.petty_cash_balance), amt=cur.format(self.amount)))
        partner = journal.sudo().petty_cash_partner_id
        label = self.reason or self.env._("Petty cash returned by %s", journal.petty_cash_employee_id.name)
        move = self.env['account.move'].create({
            'move_type': 'entry',
            'journal_id': journal.id,
            'date': self.date,
            'ref': label,
            'petty_cash_operation': 'return',
            'line_ids': [
                Command.create({'name': label,
                                'account_id': self.dest_journal_id._petty_cash_counterpart_account('inbound').id,
                                'partner_id': partner.id, 'debit': self.amount, 'credit': 0.0}),
                Command.create({'name': label, 'account_id': journal.default_account_id.id,
                                'partner_id': partner.id, 'debit': 0.0, 'credit': self.amount}),
            ],
        })
        if self.auto_post:
            move.action_post()
        action = self.env['ir.actions.act_window']._for_xml_id('paseo_ms_petty_cash.action_petty_cash_return')
        action['domain'] = [('id', '=', move.id)]
        action['context'] = {}
        return action

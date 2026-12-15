# -*- coding: utf-8 -*-
from odoo import api, fields, models, Command
from odoo.exceptions import UserError

from ..models.account_journal import MANAGER_GROUP


class PettyCashTransferWizard(models.TransientModel):
    """Holder to holder transfer, the standard Odoo way for liquidity transfers:
    two journal entries (one in each holder journal) through a reconcilable
    transfer account, reconciled together.

        source holder journal : Dr Transfer account / Cr source holder cash
        destination journal   : Dr destination holder cash / Cr Transfer account
    """
    _name = 'paseo.petty.cash.transfer.wizard'
    _description = 'Petty Cash Holder to Holder Transfer'

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    is_manager = fields.Boolean(compute='_compute_is_manager')
    source_journal_id = fields.Many2one(
        'account.journal', string="From Holder", required=True,
        default=lambda self: self._default_source_journal(),
        domain="[('is_petty_cash', '=', True), ('company_id', '=', company_id)]")
    # a selection (not a many2one) so holders can pick a colleague without read access on his journal
    dest_holder = fields.Selection(selection='_selection_dest_holders', string="To Holder", required=True)
    dest_journal_id = fields.Many2one('account.journal', compute='_compute_dest_journal', compute_sudo=True)
    source_balance = fields.Monetary(related='source_journal_id.petty_cash_balance', string="From: Cash In Hand")
    dest_balance = fields.Monetary(related='dest_journal_id.petty_cash_balance', string="To: Cash In Hand")
    dest_limit = fields.Monetary(related='dest_journal_id.petty_cash_limit', string="To: Cash Limit")
    amount = fields.Monetary(required=True)
    date = fields.Date(required=True, default=fields.Date.context_today)
    memo = fields.Char(string="Reason", required=True,
                       help="e.g. Hand-over before leave, site materials for project X")

    @api.model
    def _selection_dest_holders(self):
        holders = self.env['account.journal'].sudo().search([
            ('is_petty_cash', '=', True), ('company_id', 'in', self.env.companies.ids)], order='name')
        return [(str(j.id), j.name) for j in holders]

    @api.depends('dest_holder')
    def _compute_dest_journal(self):
        for wiz in self:
            wiz.dest_journal_id = int(wiz.dest_holder) if wiz.dest_holder else False

    @api.depends_context('uid')
    def _compute_is_manager(self):
        self.is_manager = self.env.user.has_group(MANAGER_GROUP)

    @api.model
    def _default_source_journal(self):
        if self.env.user.has_group(MANAGER_GROUP):
            return False
        return self.env['account.journal'].search([
            ('is_petty_cash', '=', True), ('petty_cash_user_id', '=', self.env.uid),
            ('company_id', '=', self.env.company.id)], limit=1)

    def _check_transfer(self):
        self.ensure_one()
        source, dest = self.source_journal_id.sudo(), self.dest_journal_id.sudo()
        if not self.env.su and not self.env.user.has_group(MANAGER_GROUP):
            if not self.company_id.petty_cash_allow_user_transfer:
                raise UserError(self.env._("Only Petty Cash Managers can transfer cash between holders."))
            if source.petty_cash_user_id != self.env.user:
                raise UserError(self.env._("You can only transfer cash from your own petty cash."))
        if source == dest:
            raise UserError(self.env._("Choose two different holders."))
        if not (source.active and dest.active):
            raise UserError(self.env._("Both holders must be active."))
        if source.company_id != dest.company_id:
            raise UserError(self.env._("Both holders must belong to the same company."))
        cur = source.petty_cash_currency_id
        if cur.compare_amounts(self.amount, 0.0) <= 0:
            raise UserError(self.env._("The amount must be greater than zero."))
        (source | dest)._petty_cash_refresh()
        source._petty_cash_check_can_spend(self.amount)
        if dest.petty_cash_limit and cur.compare_amounts(dest.petty_cash_balance + self.amount,
                                                         dest.petty_cash_limit) > 0:
            raise UserError(self.env._(
                "%(name)s would hold %(total)s, above the cash limit of %(limit)s.",
                name=dest.name, total=cur.format(dest.petty_cash_balance + self.amount),
                limit=cur.format(dest.petty_cash_limit)))

    def action_transfer(self):
        self.ensure_one()
        self._check_transfer()
        # users allowed by the setting have no accounting rights: entries are created as superuser
        Move = self.env['account.move'].sudo() if not self.env.user.has_group(MANAGER_GROUP) \
            else self.env['account.move']
        source, dest = self.source_journal_id.sudo(), self.dest_journal_id.sudo()
        transfer_account = self.company_id._petty_cash_get_transfer_account()
        label = self.memo or self.env._(
            "Petty cash transfer %(src)s → %(dst)s",
            src=source.petty_cash_employee_id.name, dst=dest.petty_cash_employee_id.name)

        def _vals(journal, debit_account, credit_account, partner):
            return {
                'move_type': 'entry',
                'journal_id': journal.id,
                'date': self.date,
                'ref': label,
                'petty_cash_operation': 'transfer',
                'line_ids': [
                    Command.create({'name': label, 'account_id': debit_account.id, 'partner_id': partner.id,
                                    'debit': self.amount, 'credit': 0.0}),
                    Command.create({'name': label, 'account_id': credit_account.id, 'partner_id': partner.id,
                                    'debit': 0.0, 'credit': self.amount}),
                ],
            }
        out_move, in_move = Move.create([
            _vals(source, transfer_account, source.default_account_id, dest.petty_cash_partner_id),
            _vals(dest, dest.default_account_id, transfer_account, source.petty_cash_partner_id),
        ])
        out_move.petty_cash_transfer_move_id = in_move
        in_move.petty_cash_transfer_move_id = out_move
        (out_move | in_move).action_post()
        if transfer_account.reconcile:
            (out_move | in_move).line_ids.filtered(lambda l: l.account_id == transfer_account).reconcile()
        amount_txt = self.currency_id.format(self.amount)
        if dest.petty_cash_user_id:
            in_move.message_post(
                body=self.env._("%(amt)s received from %(src)s.", amt=amount_txt, src=source.name),
                partner_ids=dest.petty_cash_user_id.partner_id.ids)
        out_move.message_post(body=self.env._("%(amt)s given to %(dst)s.", amt=amount_txt, dst=dest.name))
        if not self.env.user.has_group(MANAGER_GROUP):
            return {'type': 'ir.actions.act_window_close'}
        action = self.env['ir.actions.act_window']._for_xml_id('paseo_ms_petty_cash.action_petty_cash_transfer')
        action['domain'] = [('id', 'in', (out_move | in_move).ids)]
        action['context'] = {}
        return action

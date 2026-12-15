# -*- coding: utf-8 -*-
from odoo import api, fields, models, Command
from odoo.exceptions import UserError


class PettyCashFundWizard(models.TransientModel):
    """Send money to one or several holders: one standard journal entry per holder
    (Dr holder cash account / Cr bank or cash journal)."""
    _name = 'paseo.petty.cash.fund.wizard'
    _description = 'Send Petty Cash Funds'

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    date = fields.Date(required=True, default=fields.Date.context_today)
    source_journal_id = fields.Many2one(
        'account.journal', string="Paid From", required=True,
        default=lambda self: self._default_source_journal(),
        domain="[('type', 'in', ('bank', 'cash')), ('is_petty_cash', '=', False), ('company_id', '=', company_id), ('currency_id', 'in', (False, currency_id))]")
    memo = fields.Char(string="Purpose", required=True, help="e.g. Site materials for project X")
    mode = fields.Selection([
        ('equal', 'Same amount to everyone'),
        ('topup', 'Top-up each holder to their limit'),
        ('manual', 'Enter amount per holder'),
    ], default='manual', required=True, string="How much?")
    amount_each = fields.Monetary(string="Amount per Holder")
    journal_ids = fields.Many2many(
        'account.journal', string="Cash Holders",
        domain="[('is_petty_cash', '=', True), ('company_id', '=', company_id)]")
    line_ids = fields.One2many('paseo.petty.cash.fund.wizard.line', 'wizard_id', string="Transfers")
    auto_post = fields.Boolean(string="Post immediately", default=True,
                               help="Unticked: entries are created in draft for the accountant to post.")
    total_amount = fields.Monetary(compute='_compute_total')
    holder_count = fields.Integer(compute='_compute_total')

    @api.model
    def _default_source_journal(self):
        """Company setting first, then the journal flagged as Company Owner Account,
        then the first bank/cash journal. Any journal stays selectable."""
        company = self.env.company
        owner = self.env['account.journal']._petty_cash_owner_journals(company).filtered(
            lambda j: not j.currency_id or j.currency_id == company.currency_id)[:1]
        return company.petty_cash_source_journal_id or owner or self.env['account.journal'].search([
            ('type', 'in', ('cash', 'bank')), ('is_petty_cash', '=', False), ('company_id', '=', company.id),
            ('currency_id', 'in', (False, company.currency_id.id)),
        ], order='type, sequence, id', limit=1)

    @api.depends('line_ids.amount')
    def _compute_total(self):
        for wiz in self:
            wiz.total_amount = sum(wiz.line_ids.mapped('amount'))
            wiz.holder_count = len(wiz.line_ids.filtered(lambda l: l.amount > 0))

    def _line_amount(self, journal, previous=0.0):
        if self.mode == 'equal':
            return self.amount_each
        if self.mode == 'topup':
            return max(journal.petty_cash_limit - journal.petty_cash_balance, 0.0) if journal.petty_cash_limit else 0.0
        return previous

    @api.onchange('journal_ids', 'mode', 'amount_each')
    def _onchange_build_lines(self):
        previous = {line.journal_id._origin.id: line.amount for line in self.line_ids if line.journal_id}
        previous_note = {line.journal_id._origin.id: line.note for line in self.line_ids if line.journal_id}
        commands = [Command.clear()]
        for journal in self.journal_ids:
            jid = journal._origin.id or journal.id
            commands.append(Command.create({
                'journal_id': jid,
                'amount': self._line_amount(journal._origin or journal, previous.get(jid, 0.0)),
                # keep whatever the user already typed for this holder; otherwise default
                # to the overall Purpose so the required field isn't left blank
                'note': previous_note.get(jid) or self.memo,
            }))
        self.line_ids = commands

    @api.onchange('memo')
    def _onchange_memo(self):
        # only pre-fill lines left blank; never overwrite a holder-specific purpose already typed
        for line in self.line_ids:
            if not line.note:
                line.note = self.memo

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        journal_ids = self.env.context.get('default_journal_ids')
        if not journal_ids and self.env.context.get('active_model') == 'account.journal':
            journal_ids = self.env.context.get('active_ids')
        if journal_ids and 'line_ids' in fields_list:
            journals = self.env['account.journal'].browse(journal_ids).filtered(lambda j: j.is_petty_cash and j.active)
            memo = res.get('memo')
            res['journal_ids'] = [Command.set(journals.ids)]
            res['line_ids'] = [Command.create({'journal_id': j.id, 'amount': 0.0, 'note': memo}) for j in journals]
        return res

    def action_send(self):
        self.ensure_one()
        self.env['account.journal']._petty_cash_check_manager()
        lines = self.line_ids.filtered(lambda l: l.journal_id and l.amount > 0)
        if not lines:
            raise UserError(self.env._("Enter an amount for at least one holder."))
        lines.journal_id._petty_cash_refresh()
        credit_account = self.source_journal_id._petty_cash_counterpart_account('outbound')
        # "Bank" or "Cash", so the holder and the dashboard can see where the money came from
        source_kind = self.env._("Bank") if self.source_journal_id.type == 'bank' else self.env._("Cash")
        moves_vals = []
        purposes = []
        for line in lines:
            journal = line.journal_id
            cur = journal.petty_cash_currency_id
            if journal.petty_cash_limit and cur.compare_amounts(
                    journal.petty_cash_balance + line.amount, journal.petty_cash_limit) > 0:
                raise UserError(self.env._(
                    "%(name)s would hold %(total)s, above the cash limit of %(limit)s.\n"
                    "Reduce the amount or raise the limit on the holder.",
                    name=journal.name, total=cur.format(journal.petty_cash_balance + line.amount),
                    limit=cur.format(journal.petty_cash_limit)))
            partner = journal.sudo().petty_cash_partner_id
            purpose = line.note or self.memo
            label = self.env._(
                "Received from %(kind)s: %(src)s — %(purpose)s",
                kind=source_kind, src=self.source_journal_id.name, purpose=purpose)
            purposes.append(purpose)
            moves_vals.append({
                'move_type': 'entry',
                'journal_id': journal.id,
                'date': self.date,
                'ref': label,
                'petty_cash_operation': 'issue',
                'petty_cash_source_journal_id': self.source_journal_id.id,
                'line_ids': [
                    Command.create({'name': label, 'account_id': journal.default_account_id.id,
                                    'partner_id': partner.id, 'debit': line.amount, 'credit': 0.0}),
                    Command.create({'name': label, 'account_id': credit_account.id,
                                    'partner_id': partner.id, 'debit': 0.0, 'credit': line.amount}),
                ],
            })
        moves = self.env['account.move'].create(moves_vals)
        if self.auto_post:
            moves.action_post()
        for move, purpose in zip(moves, purposes):
            user = move.journal_id.sudo().petty_cash_user_id
            if user:
                move.message_post(
                    body=self.env._(
                        "%(amt)s received from %(kind)s (%(src)s), sent by %(sender)s. Purpose: %(purpose)s",
                        amt=move.currency_id.format(move.amount_total), kind=source_kind,
                        src=self.source_journal_id.name, sender=self.env.user.name, purpose=purpose),
                    partner_ids=user.partner_id.ids)
        action = self.env['ir.actions.act_window']._for_xml_id('paseo_ms_petty_cash.action_petty_cash_issue')
        action['domain'] = [('id', 'in', moves.ids)]
        action['context'] = {}
        return action


class PettyCashFundWizardLine(models.TransientModel):
    _name = 'paseo.petty.cash.fund.wizard.line'
    _description = 'Send Petty Cash Funds Line'

    wizard_id = fields.Many2one('paseo.petty.cash.fund.wizard', required=True, ondelete='cascade')
    journal_id = fields.Many2one('account.journal', string="Cash Holder", required=True,
                                 domain="[('is_petty_cash', '=', True)]")
    currency_id = fields.Many2one(related='wizard_id.currency_id')
    current_balance = fields.Monetary(related='journal_id.petty_cash_balance', string="Cash In Hand")
    limit_amount = fields.Monetary(related='journal_id.petty_cash_limit', string="Limit")
    amount = fields.Monetary(string="Amount to Send")
    new_balance = fields.Monetary(compute='_compute_new_balance', string="New Balance")
    note = fields.Char(string="Purpose", required=True)

    @api.depends('amount', 'current_balance')
    def _compute_new_balance(self):
        for line in self:
            line.new_balance = line.current_balance + line.amount

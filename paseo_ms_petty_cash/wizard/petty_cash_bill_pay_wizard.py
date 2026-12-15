# -*- coding: utf-8 -*-
from odoo import api, fields, models, Command
from odoo.exceptions import UserError


class PettyCashBillPayWizard(models.TransientModel):
    """Pay one or several purchase bills (vendor bills of purchase orders) from an
    employee's petty cash: standard payments in the holder's cash journal.

    Each bill gets its own editable "Amount to Pay" line (``line_ids``): it defaults to the
    full amount due but can be reduced for a partial payment – the rest is left open on the
    bill (payment_state stays/becomes "partial")."""
    _name = 'paseo.petty.cash.bill.pay.wizard'
    _description = 'Pay Purchase Bills from Petty Cash'

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    move_ids = fields.Many2many(
        'account.move', string="Purchase Bills", required=True,
        domain="[('move_type', '=', 'in_invoice'), ('company_id', '=', company_id),"
               " ('state', '=', 'posted'), ('payment_state', 'in', ('not_paid', 'partial'))]",
        help="Only confirmed (posted) bills can be paid from petty cash.")
    line_ids = fields.One2many('paseo.petty.cash.bill.pay.wizard.line', 'wizard_id', string="Bills to Pay")
    journal_id = fields.Many2one(
        'account.journal', string="Paid by (Cash Holder)", required=True,
        domain="[('is_petty_cash', '=', True), ('company_id', '=', company_id)]")
    holder_balance = fields.Monetary(related='journal_id.petty_cash_balance', string="Holder Cash In Hand")
    date = fields.Date(string="Payment Date", required=True, default=fields.Date.context_today)
    amount_total = fields.Monetary(compute='_compute_amount', string="Amount to Pay")
    bill_count = fields.Integer(compute='_compute_amount')
    partial_count = fields.Integer(compute='_compute_amount')
    balance_after = fields.Monetary(compute='_compute_amount', string="Cash In Hand After")
    over_balance = fields.Boolean(compute='_compute_amount')

    @api.model
    def _line_vals(self, move):
        return {'move_id': move.id, 'amount': move.amount_residual}

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        if not res.get('move_ids') and self.env.context.get('active_model') == 'account.move':
            moves = self.env['account.move'].browse(self.env.context.get('active_ids', []))
            moves = moves.filtered(lambda m: m.move_type == 'in_invoice' and m.state == 'posted'
                                   and m.payment_state in ('not_paid', 'partial'))
            res['move_ids'] = [(6, 0, moves.ids)]
        if res.get('move_ids') and 'line_ids' in fields_list:
            moves = self.env['account.move'].browse(res['move_ids'][0][2])
            res['line_ids'] = [Command.create(self._line_vals(m)) for m in moves]
        return res

    @api.onchange('move_ids')
    def _onchange_build_lines(self):
        previous = {line.move_id._origin.id: line.amount for line in self.line_ids if line.move_id}
        commands = [Command.clear()]
        for move in self.move_ids:
            source = move._origin or move
            mid = source.id or move.id
            vals = self._line_vals(source)
            if mid in previous:
                vals['amount'] = previous[mid]
            commands.append(Command.create(vals))
        self.line_ids = commands

    @api.depends('line_ids.amount', 'move_ids', 'journal_id', 'holder_balance')
    def _compute_amount(self):
        for wiz in self:
            bills = wiz.move_ids
            wiz.amount_total = sum(wiz.line_ids.mapped('amount'))
            wiz.bill_count = len(bills)
            wiz.partial_count = len(wiz.line_ids.filtered(
                lambda l: l.amount_due and wiz.currency_id.compare_amounts(l.amount, l.amount_due) < 0))
            wiz.balance_after = wiz.holder_balance - wiz.amount_total
            wiz.over_balance = bool(
                wiz.journal_id and not wiz.journal_id.petty_cash_allow_negative
                and wiz.currency_id.compare_amounts(wiz.amount_total, wiz.holder_balance) > 0)

    def _check_bills(self):
        self.ensure_one()
        journal = self.journal_id
        if not self.line_ids:
            raise UserError(self.env._("Select at least one purchase bill to pay."))
        for line in self.line_ids:
            bill = line.move_id
            if bill.move_type != 'in_invoice' or bill.state == 'cancel':
                raise UserError(self.env._("%s is not a vendor bill that can be paid.", bill.display_name))
            if bill.state != 'posted':
                raise UserError(self.env._(
                    "%s is not confirmed yet: a bill must be posted before it can be paid from petty cash.",
                    bill.display_name))
            if bill.payment_state not in ('not_paid', 'partial'):
                raise UserError(self.env._("%s is already paid.", bill.display_name))
            if bill.company_id != journal.company_id:
                raise UserError(self.env._(
                    "%(bill)s belongs to %(company)s: choose a cash holder of that company.",
                    bill=bill.display_name, company=bill.company_id.name))
            if bill.currency_id != bill.company_id.currency_id:
                raise UserError(self.env._(
                    "%(bill)s is in %(cur)s: petty cash only pays bills in the company currency.",
                    bill=bill.display_name, cur=bill.currency_id.name))
            if self.currency_id.compare_amounts(line.amount, 0.0) <= 0:
                raise UserError(self.env._(
                    "Enter a payment amount greater than zero for %s.", bill.display_name))
            if self.currency_id.compare_amounts(line.amount, line.amount_due) > 0:
                raise UserError(self.env._(
                    "The amount to pay for %(bill)s (%(amt)s) cannot be more than the %(due)s due.",
                    bill=bill.display_name, amt=self.currency_id.format(line.amount),
                    due=self.currency_id.format(line.amount_due)))
        journal.sudo()._petty_cash_check_can_spend(self.amount_total)

    def action_pay(self):
        self.ensure_one()
        self.env['account.journal']._petty_cash_check_manager()
        self._check_bills()
        bills = self.move_ids
        amount_due_by_bill = {line.move_id.id: line.amount_due for line in self.line_ids}
        amounts = {line.move_id.id: line.amount for line in self.line_ids}
        bills.write({'petty_cash_journal_ids': [Command.link(self.journal_id.id)]})
        payments = bills._petty_cash_pay(payment_date=self.date, amounts=amounts, journal=self.journal_id)
        for bill in bills:
            amount, due = amounts.get(bill.id, 0.0), amount_due_by_bill.get(bill.id, 0.0)
            if due and self.currency_id.compare_amounts(amount, due) < 0:
                bill.message_post(body=self.env._(
                    "Partially paid (%(amt)s of %(due)s) from the petty cash of %(holder)s.",
                    amt=self.currency_id.format(amount), due=self.currency_id.format(due),
                    holder=self.journal_id.petty_cash_employee_id.name))
            else:
                bill.message_post(body=self.env._(
                    "Paid from the petty cash of %s.", self.journal_id.petty_cash_employee_id.name))
        action = self.env['ir.actions.act_window']._for_xml_id('paseo_ms_petty_cash.action_petty_cash_vendor_bills')
        action['domain'] = [('id', 'in', bills.ids)]
        action['context'] = {}
        action['name'] = self.env._("Paid Purchase Bills (%s payments)", len(payments))
        return action


class PettyCashBillPayWizardLine(models.TransientModel):
    _name = 'paseo.petty.cash.bill.pay.wizard.line'
    _description = 'Pay Purchase Bills from Petty Cash Line'

    wizard_id = fields.Many2one('paseo.petty.cash.bill.pay.wizard', required=True, ondelete='cascade')
    move_id = fields.Many2one('account.move', string="Purchase Bill", required=True)
    currency_id = fields.Many2one(related='wizard_id.currency_id')
    partner_id = fields.Many2one(related='move_id.partner_id', string="Vendor")
    invoice_date = fields.Date(related='move_id.invoice_date', string="Bill Date")
    invoice_origin = fields.Char(related='move_id.invoice_origin', string="Purchase Order")
    state = fields.Selection(related='move_id.state')
    amount_due = fields.Monetary(compute='_compute_amount_due', string="Amount Due")
    amount = fields.Monetary(string="Amount to Pay", required=True,
                             help="Full amount due by default; reduce it for a partial payment "
                                  "from petty cash – the remainder stays due on the bill.")

    @api.depends('move_id.amount_residual', 'move_id.amount_total', 'move_id.state')
    def _compute_amount_due(self):
        for line in self:
            move = line.move_id
            line.amount_due = move.amount_residual if move.state == 'posted' else move.amount_total

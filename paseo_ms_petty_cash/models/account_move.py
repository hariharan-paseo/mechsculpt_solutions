# -*- coding: utf-8 -*-
from odoo import api, fields, models, Command
from odoo.exceptions import UserError, ValidationError

from .account_journal import PETTY_CASH_OPERATIONS


class AccountMove(models.Model):
    _inherit = 'account.move'

    petty_cash_operation = fields.Selection(
        PETTY_CASH_OPERATIONS, string="Petty Cash Operation", copy=False, readonly=True,
        index='btree_not_null',
        help="Technical classification of the entries of petty cash holder journals.")
    petty_cash_transfer_move_id = fields.Many2one(
        'account.move', string="Counterpart Transfer", copy=False, readonly=True,
        help="Entry in the other holder's journal for a holder-to-holder transfer.")
    petty_cash_source_journal_id = fields.Many2one(
        'account.journal', string="Received From", copy=False, readonly=True, index='btree_not_null',
        help="Bank or cash journal the funds were sent from (set on 'Send Funds' entries), "
             "so the holder and the dashboard can see the money was received from the bank/cash account.")
    # vendor bills paid by employees from their petty cash (several holders may contribute)
    petty_cash_journal_ids = fields.Many2many(
        'account.journal', 'account_move_petty_cash_journal_rel', 'move_id', 'journal_id',
        string="Paid by Petty Cash", copy=False,
        domain="[('is_petty_cash', '=', True), ('company_id', '=', company_id)]",
        help="Cash holders who paid this vendor bill from their petty cash. The bill must be "
             "confirmed (posted) first; several holders can pay parts of the same bill.")
    petty_cash_holder_count = fields.Integer(compute='_compute_petty_cash_holders')
    petty_cash_holder_balance = fields.Monetary(
        string="Holders Cash In Hand", compute='_compute_petty_cash_holders',
        currency_field='petty_cash_holder_currency_id')
    petty_cash_holder_currency_id = fields.Many2one(related='company_id.currency_id', string='Petty Cash Currency')
    is_purchase_bill = fields.Boolean(
        string="From Purchase Order", compute='_compute_is_purchase_bill', search='_search_is_purchase_bill',
        help="Vendor bill created from (or matched with) a purchase order.")
    is_petty_cash_move = fields.Boolean(related='journal_id.is_petty_cash', string="Petty Cash Entry")
    petty_cash_employee_id = fields.Many2one(
        'hr.employee', related='journal_id.petty_cash_employee_id', string="Cash Holder")

    @api.depends('petty_cash_journal_ids.petty_cash_balance')
    def _compute_petty_cash_holders(self):
        for move in self:
            journals = move.petty_cash_journal_ids.sudo()
            move.petty_cash_holder_count = len(journals)
            move.petty_cash_holder_balance = sum(journals.mapped('petty_cash_balance'))

    def _compute_is_purchase_bill(self):
        for move in self:
            move.is_purchase_bill = bool(move.invoice_line_ids.purchase_line_id)

    def _search_is_purchase_bill(self, operator, value):
        if operator not in ('in', 'not in'):
            return NotImplemented
        positive = (True in value) == (operator == 'in')
        return [('invoice_line_ids.purchase_line_id', '!=' if positive else '=', False)]

    def _petty_cash_classify(self):
        for move in self:
            if move.petty_cash_operation or not move.journal_id.is_petty_cash:
                continue
            operation = 'other'
            if move.reversed_entry_id.petty_cash_operation:
                operation = move.reversed_entry_id.petty_cash_operation
            elif move.expense_ids:
                expense = move.expense_ids[:1]
                operation = 'purchase' if expense.existing_bill_id else 'expense'
            elif move.origin_payment_id:
                payment = move.origin_payment_id
                if payment.partner_type == 'supplier' and payment.payment_type == 'outbound':
                    operation = 'purchase'
            move.petty_cash_operation = operation

    def _post(self, soft=True):
        posted = super()._post(soft=soft)
        posted.filtered(lambda m: m.journal_id.is_petty_cash and not m.petty_cash_operation)._petty_cash_classify()
        bills = posted.filtered(
            lambda m: m.move_type == 'in_invoice' and len(m.petty_cash_journal_ids) == 1
            and m.company_id.petty_cash_bill_auto_pay and not m.currency_id.is_zero(m.amount_residual))
        if bills and not self.env.context.get('petty_cash_no_auto_pay'):
            bills._petty_cash_pay()
        return posted

    def _petty_cash_pay(self, payment_date=None, amounts=None, journal=None):
        """Pay posted vendor bills from a holder journal (standard payment register).

        Only confirmed (posted) bills are paid from petty cash: a draft bill is skipped.

        `journal`: the holder paying now. Without it the single holder already set on the
        bill is used; when the bill lists several holders the paying one must be given,
        because the module cannot guess which of them hands over the cash.

        `amounts`: optional {bill_id: amount} to pay less than the full amount due – a partial
        payment from petty cash. The bill is left in its "partial" payment state for the rest.
        Without an entry (or the full amount due), the bill is paid in full, as before.
        """
        payments = self.env['account.payment']
        amounts = amounts or {}
        for bill in self:
            if bill.state != 'posted' or bill.payment_state in ('paid', 'in_payment', 'reversed') \
                    or bill.currency_id.is_zero(bill.amount_residual):
                continue
            holders = bill.petty_cash_journal_ids
            if not journal and len(holders) > 1:
                raise UserError(self.env._(
                    "%s lists several cash holders: use 'Pay from Petty Cash' and pick the one paying.",
                    bill.display_name))
            pay_journal = journal or holders[:1]
            if not pay_journal or not pay_journal.active:
                raise UserError(self.env._("Select an active cash holder to pay %s.", bill.name))
            wizard = self.env['account.payment.register'].with_context(
                active_model='account.move', active_ids=bill.ids).create({
                    'journal_id': pay_journal.id,
                    'payment_date': payment_date or bill.invoice_date or bill.date,
                })
            amount = amounts.get(bill.id)
            if amount and not bill.currency_id.is_zero(amount - wizard.amount):
                if bill.currency_id.compare_amounts(amount, wizard.amount) > 0:
                    raise UserError(self.env._(
                        "The amount to pay for %(bill)s cannot be more than the %(due)s due.",
                        bill=bill.display_name, due=bill.currency_id.format(wizard.amount)))
                if bill.currency_id.compare_amounts(amount, 0.0) <= 0:
                    raise UserError(self.env._(
                        "Enter a payment amount greater than zero for %s.", bill.display_name))
                wizard.amount = amount  # partial payment: the rest is left open on the bill
            pay_journal.sudo()._petty_cash_check_can_spend(wizard.amount)
            payments |= wizard._create_payments()
            if pay_journal not in holders:
                bill.petty_cash_journal_ids = [Command.link(pay_journal.id)]
        return payments

    def action_petty_cash_pay(self):
        """Open the 'Pay from Petty Cash' wizard for the selected purchase bills."""
        bills = self.filtered(lambda m: m.move_type == 'in_invoice' and m.state == 'posted'
                              and m.payment_state in ('not_paid', 'partial'))
        if not bills:
            raise UserError(self.env._(
                "Petty cash only pays confirmed bills: select posted vendor bills that are "
                "not fully paid yet."))
        holders = bills.petty_cash_journal_ids
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._("Pay from Petty Cash"),
            'res_model': 'paseo.petty.cash.bill.pay.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_move_ids': bills.ids,
                'default_journal_id': holders.id if len(holders) == 1 else False,
                'default_company_id': bills[:1].company_id.id,
            },
        }

    def action_open_petty_cash_transfer_counterpart(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'account.move',
            'res_id': self.petty_cash_transfer_move_id.id,
            'view_mode': 'form',
        }

    @api.constrains('petty_cash_journal_ids', 'currency_id', 'company_id')
    def _check_petty_cash_bill(self):
        for move in self.filtered('petty_cash_journal_ids'):
            journals = move.petty_cash_journal_ids.sudo()
            if move.move_type not in ('in_invoice', 'in_refund'):
                raise ValidationError(self.env._("Only vendor bills can be paid by petty cash."))
            if any(j.company_id != move.company_id for j in journals):
                raise ValidationError(self.env._("Every cash holder must belong to the bill's company."))
            if move.currency_id != move.company_id.currency_id:
                raise ValidationError(self.env._(
                    "A bill paid by petty cash must be in the company currency (%s).",
                    move.company_id.currency_id.name))

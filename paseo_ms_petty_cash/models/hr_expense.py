# -*- coding: utf-8 -*-
"""Petty cash expenses are standard expenses paid by the company from the
holder's cash journal: the standard submit / approve / refuse flow applies and
approval creates the payment entry that reduces the holder's cash in hand."""
from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError


class HrExpense(models.Model):
    _inherit = 'hr.expense'

    petty_cash_journal_id = fields.Many2one(
        'account.journal', string="Paid From Petty Cash",
        compute='_compute_petty_cash_journal_id', store=True, readonly=False, precompute=True,
        index='btree_not_null', tracking=True,
        domain="[('is_petty_cash', '=', True), ('company_id', '=', company_id)]",
        help="Petty cash holder journal paying this expense.")
    # kept for data compatibility: vendor purchases are now recorded as vendor bills
    petty_cash_type = fields.Selection(
        [('expense', 'Direct Expense'), ('purchase', 'Vendor Purchase')],
        string="Petty Cash Type", default='expense')
    petty_cash_balance = fields.Monetary(
        string="Cash In Hand", compute='_compute_petty_cash_info', compute_sudo=True,
        currency_field='petty_cash_currency_id')
    petty_cash_currency_id = fields.Many2one(
        'res.currency', compute='_compute_petty_cash_info', compute_sudo=True)
    petty_cash_over_balance = fields.Boolean(compute='_compute_petty_cash_info', compute_sudo=True)

    @api.depends('employee_id', 'payment_mode', 'company_id')
    def _compute_petty_cash_journal_id(self):
        auto = self.env.context.get('petty_cash_mode')
        Journal = self.env['account.journal'].sudo()
        for expense in self:
            journal = expense.petty_cash_journal_id
            if expense.payment_mode != 'company_account':
                expense.petty_cash_journal_id = False
            elif journal and journal.sudo().petty_cash_employee_id == expense.employee_id:
                continue
            elif auto and expense.employee_id:
                expense.petty_cash_journal_id = Journal.search([
                    ('is_petty_cash', '=', True),
                    ('petty_cash_employee_id', '=', expense.employee_id.id),
                    ('company_id', '=', (expense.company_id or self.env.company).id),
                ], limit=1).id
            else:
                expense.petty_cash_journal_id = False

    @api.depends('selectable_payment_method_line_ids', 'petty_cash_journal_id')
    def _compute_payment_method_line_id(self):
        petty = self.filtered('petty_cash_journal_id')
        super(HrExpense, self - petty)._compute_payment_method_line_id()
        for expense in petty:
            expense.payment_method_line_id = expense.petty_cash_journal_id._petty_cash_outbound_line()

    @api.depends('product_has_cost', 'petty_cash_journal_id')
    def _compute_currency_id(self):
        super()._compute_currency_id()
        for expense in self.filtered(lambda e: e.petty_cash_journal_id and e.state == 'draft'):
            expense.currency_id = expense.company_currency_id

    def _petty_cash_amount(self):
        """Amount of the expense in company currency (= holder currency)."""
        self.ensure_one()
        return self.total_amount

    @api.depends('petty_cash_journal_id', 'total_amount', 'total_amount_currency', 'state')
    def _compute_petty_cash_info(self):
        for expense in self:
            journal = expense.petty_cash_journal_id
            cur = journal.petty_cash_currency_id or expense.company_currency_id
            expense.petty_cash_currency_id = cur
            expense.petty_cash_balance = journal.petty_cash_balance if journal else 0.0
            expense.petty_cash_over_balance = bool(
                journal and expense.state in ('draft', 'submitted') and not journal.petty_cash_allow_negative
                and cur.compare_amounts(expense._petty_cash_amount(), journal.petty_cash_balance) > 0)

    @api.constrains('petty_cash_journal_id', 'employee_id', 'payment_mode', 'currency_id')
    def _check_petty_cash_journal(self):
        for expense in self.filtered('petty_cash_journal_id'):
            journal = expense.petty_cash_journal_id.sudo()
            if expense.payment_mode != 'company_account':
                raise ValidationError(self.env._("A petty cash expense must be paid by the company."))
            if expense.currency_id != expense.company_currency_id:
                raise ValidationError(self.env._(
                    "Petty cash expenses are recorded in the company currency (%s).",
                    expense.company_currency_id.name))
            if journal.company_id != expense.company_id:
                raise ValidationError(self.env._("The cash holder must belong to the expense's company."))
            if journal.petty_cash_employee_id != expense.employee_id:
                raise ValidationError(self.env._(
                    "%(journal)s is the petty cash of %(holder)s, not of %(employee)s.",
                    journal=journal.name, holder=journal.petty_cash_employee_id.name,
                    employee=expense.employee_id.name))

    # ------------------------------------------------------------------
    # Workflow hooks
    # ------------------------------------------------------------------
    def _petty_cash_check_submit(self):
        for expense in self:
            journal = expense.petty_cash_journal_id.sudo()
            if expense.company_id.petty_cash_receipt_required and not expense.nb_attachment:
                raise UserError(self.env._("Please attach the bill / receipt of '%s'.", expense.name))
            others = self.sudo().search([
                ('petty_cash_journal_id', '=', journal.id), ('state', '=', 'submitted'),
                ('id', 'not in', self.ids)])
            needed = sum(e._petty_cash_amount() for e in others) + sum(
                e._petty_cash_amount() for e in self if e.petty_cash_journal_id == expense.petty_cash_journal_id)
            journal._petty_cash_check_can_spend(needed)

    def action_submit(self):
        self.filtered(lambda e: e.petty_cash_journal_id and e.state == 'draft')._petty_cash_check_submit()
        return super().action_submit()

    def _can_be_autovalidated(self):
        res = super()._can_be_autovalidated()
        if res or not self.petty_cash_journal_id:
            return res
        limit = self.company_id.petty_cash_auto_approve_limit
        bill_ok = self.existing_bill_id or not self.has_existing_bill
        return bool(limit and bill_ok and self.company_currency_id.compare_amounts(self.total_amount, limit) <= 0)

    def _do_approve(self):
        for journal, expenses in self.filtered(
                lambda e: e.petty_cash_journal_id and e.state in ('draft', 'submitted')
        ).grouped('petty_cash_journal_id').items():
            journal.sudo()._petty_cash_check_can_spend(sum(e._petty_cash_amount() for e in expenses))
        return super()._do_approve()

    def _create_move(self):
        res = super()._create_move()
        to_post = self.filtered(
            lambda e: e.petty_cash_journal_id and e.payment_mode == 'company_account'
            and e.company_id.petty_cash_auto_post)
        payments = to_post.sudo().account_move_id.origin_payment_id.filtered(lambda p: p.state == 'draft')
        if payments:
            payments.action_post()
        return res

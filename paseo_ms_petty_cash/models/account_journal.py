# -*- coding: utf-8 -*-
"""A petty cash holder is a standard Cash journal linked to an employee.

The journal's default account is the employee's petty cash account: every
posted journal item on it is a cash movement of that holder, so the balance,
ledger and reports all come from standard accounting data.
"""
from collections import defaultdict

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

PETTY_CASH_OPERATIONS = [
    ('issue', 'Funds Sent'),
    ('expense', 'Direct Expense'),
    ('purchase', 'Purchase Bill'),
    ('return', 'Cash Returned'),
    ('transfer', 'Holder Transfer'),
    ('other', 'Adjustment'),
]

MANAGER_GROUP = 'paseo_ms_petty_cash.group_petty_cash_manager'


class AccountJournal(models.Model):
    _inherit = 'account.journal'

    is_petty_cash = fields.Boolean(
        string="Petty Cash Holder", index=True, copy=False,
        help="This cash journal represents the petty cash held by an employee.")
    is_petty_cash_owner = fields.Boolean(
        string="Company Owner Account", index='btree_not_null', copy=False, tracking=True,
        help="Bank or cash journal of the company owner: petty cash is sent out to the holders "
             "from this account, and cash returned by the holders is received back into it.")
    petty_cash_employee_id = fields.Many2one(
        'hr.employee', string="Holder (Employee)", index='btree_not_null', copy=False, tracking=True)
    petty_cash_user_id = fields.Many2one(
        'res.users', related='petty_cash_employee_id.user_id', store=True, string="Holder User")
    petty_cash_department_id = fields.Many2one(
        'hr.department', related='petty_cash_employee_id.department_id', store=True, string="Department")
    petty_cash_job_title = fields.Char(related='petty_cash_employee_id.job_title', string="Job Title")
    petty_cash_avatar_128 = fields.Image(related='petty_cash_employee_id.avatar_128', string="Avatar")
    petty_cash_partner_id = fields.Many2one(
        'res.partner', related='petty_cash_employee_id.work_contact_id', string="Holder Contact")
    petty_cash_approver_id = fields.Many2one(
        'res.users', string="Approver", compute='_compute_petty_cash_approver',
        inverse='_inverse_petty_cash_approver', compute_sudo=True,
        help="Standard 'Expense Approver' of the employee: receives the approval activities.")
    petty_cash_limit = fields.Monetary(
        string="Cash Limit", currency_field='petty_cash_currency_id', tracking=True,
        help="Maximum amount this employee may hold. 0 = no limit.")
    petty_cash_allow_negative = fields.Boolean(
        string="Allow Negative Balance",
        help="Allow expenses greater than the cash in hand (employee advanced own money).")
    petty_cash_currency_id = fields.Many2one(
        'res.currency', compute='_compute_petty_cash_currency', string="Petty Cash Currency")

    # live figures (computed from posted journal items and pending expenses)
    petty_cash_balance = fields.Monetary(
        string="Cash In Hand", compute='_compute_petty_cash_figures', compute_sudo=True,
        currency_field='petty_cash_currency_id')
    petty_cash_received = fields.Monetary(
        string="Total Received", compute='_compute_petty_cash_figures', compute_sudo=True,
        currency_field='petty_cash_currency_id')
    petty_cash_spent = fields.Monetary(
        string="Total Spent", compute='_compute_petty_cash_figures', compute_sudo=True,
        currency_field='petty_cash_currency_id')
    petty_cash_returned = fields.Monetary(
        string="Returned", compute='_compute_petty_cash_figures', compute_sudo=True,
        currency_field='petty_cash_currency_id')
    petty_cash_transfer_in = fields.Monetary(
        string="Received from Holders", compute='_compute_petty_cash_figures', compute_sudo=True,
        currency_field='petty_cash_currency_id')
    petty_cash_transfer_out = fields.Monetary(
        string="Given to Holders", compute='_compute_petty_cash_figures', compute_sudo=True,
        currency_field='petty_cash_currency_id')
    petty_cash_pending = fields.Monetary(
        string="Pending Approval", compute='_compute_petty_cash_figures', compute_sudo=True,
        currency_field='petty_cash_currency_id')
    petty_cash_pending_count = fields.Integer(compute='_compute_petty_cash_figures', compute_sudo=True)
    petty_cash_available = fields.Monetary(
        string="Available", compute='_compute_petty_cash_figures', compute_sudo=True,
        currency_field='petty_cash_currency_id', help="Cash in hand minus expenses waiting for approval.")
    petty_cash_balance_pct = fields.Float(
        string="Balance %", compute='_compute_petty_cash_figures', compute_sudo=True)
    petty_cash_status = fields.Selection(
        [('healthy', 'Healthy'), ('low', 'Low'), ('empty', 'Empty'), ('negative', 'Overspent')],
        string="Status", compute='_compute_petty_cash_figures', compute_sudo=True)
    petty_cash_last_date = fields.Date(
        string="Last Movement", compute='_compute_petty_cash_figures', compute_sudo=True)
    petty_cash_expense_count = fields.Integer(compute='_compute_petty_cash_figures', compute_sudo=True)

    # ------------------------------------------------------------------
    # Computes
    # ------------------------------------------------------------------
    def _compute_petty_cash_currency(self):
        for journal in self:
            journal.petty_cash_currency_id = journal.currency_id or journal.company_id.currency_id

    @api.depends('petty_cash_employee_id.expense_manager_id')
    def _compute_petty_cash_approver(self):
        for journal in self:
            journal.petty_cash_approver_id = journal.petty_cash_employee_id.expense_manager_id

    def _inverse_petty_cash_approver(self):
        for journal in self:
            if journal.petty_cash_employee_id:
                journal.petty_cash_employee_id.sudo().expense_manager_id = journal.petty_cash_approver_id

    def _petty_cash_line_domain(self):
        return [
            ('account_id', 'in', self.default_account_id.ids),
            ('parent_state', '=', 'posted'),
        ]

    def _compute_petty_cash_figures(self):
        holders = self.filtered(lambda j: j.is_petty_cash and j.default_account_id and j.id)
        (self - holders).update({
            'petty_cash_balance': 0.0, 'petty_cash_received': 0.0, 'petty_cash_spent': 0.0,
            'petty_cash_returned': 0.0, 'petty_cash_transfer_in': 0.0, 'petty_cash_transfer_out': 0.0,
            'petty_cash_pending': 0.0, 'petty_cash_pending_count': 0,
            'petty_cash_available': 0.0, 'petty_cash_balance_pct': 0.0, 'petty_cash_status': False,
            'petty_cash_last_date': False, 'petty_cash_expense_count': 0,
        })
        if not holders:
            return
        Line = self.env['account.move.line']
        domain = holders._petty_cash_line_domain()
        # net per account and operation, in company currency (petty cash is kept in company currency)
        data = defaultdict(lambda: defaultdict(float))
        last = {}
        for account, operation, balance, date_max in Line._read_group(
                domain, ['account_id', 'move_id.petty_cash_operation'], ['balance:sum', 'date:max']):
            data[account.id][operation or 'other'] += balance or 0.0
            if date_max and (account.id not in last or date_max > last[account.id]):
                last[account.id] = date_max
        transfers = defaultdict(lambda: [0.0, 0.0])  # account -> [in, out]
        for idx, sign_domain in enumerate(([('balance', '>', 0)], [('balance', '<', 0)])):
            for account, balance in Line._read_group(
                    domain + [('move_id.petty_cash_operation', '=', 'transfer')] + sign_domain,
                    ['account_id'], ['balance:sum']):
                transfers[account.id][idx] = abs(balance or 0.0)
        Expense = self.env['hr.expense']
        pending = {j.id: (amount, count) for j, amount, count in Expense._read_group(
            [('petty_cash_journal_id', 'in', holders.ids), ('state', '=', 'submitted')],
            ['petty_cash_journal_id'], ['total_amount:sum', '__count'])}
        exp_counts = {j.id: count for j, count in Expense._read_group(
            [('petty_cash_journal_id', 'in', holders.ids)], ['petty_cash_journal_id'], ['__count'])}
        for journal in holders:
            acc_id = journal.default_account_id.id
            vals = data[acc_id]
            cur = journal.petty_cash_currency_id
            balance = sum(vals.values())
            received = vals.get('issue', 0.0)
            returned = -vals.get('return', 0.0)
            spent = -(vals.get('expense', 0.0) + vals.get('purchase', 0.0))
            t_in, t_out = transfers[acc_id]
            pend, pend_count = pending.get(journal.id, (0.0, 0))
            journal.petty_cash_balance = balance
            journal.petty_cash_received = received
            journal.petty_cash_returned = returned
            journal.petty_cash_transfer_in = t_in
            journal.petty_cash_transfer_out = t_out
            journal.petty_cash_spent = spent
            journal.petty_cash_pending = pend
            journal.petty_cash_pending_count = pend_count
            journal.petty_cash_available = balance - pend
            journal.petty_cash_last_date = last.get(acc_id, False)
            journal.petty_cash_expense_count = exp_counts.get(journal.id, 0)
            base = journal.petty_cash_limit or (received - returned + t_in - t_out)
            journal.petty_cash_balance_pct = max(0.0, min(100.0, balance / base * 100.0)) if base > 0 else 0.0
            threshold = journal.company_id.petty_cash_low_balance_pct or 0.0
            if cur.compare_amounts(balance, 0.0) < 0:
                status = 'negative'
            elif cur.is_zero(balance):
                status = 'empty'
            elif base > 0 and balance / base * 100.0 < threshold:
                status = 'low'
            else:
                status = 'healthy'
            journal.petty_cash_status = status

    # ------------------------------------------------------------------
    # Constraints & ORM
    # ------------------------------------------------------------------
    @api.constrains('is_petty_cash', 'type', 'petty_cash_employee_id', 'company_id', 'active', 'currency_id')
    def _check_petty_cash_holder(self):
        for journal in self.filtered('is_petty_cash'):
            if journal.type != 'cash':
                raise ValidationError(self.env._("A petty cash holder must be a journal of type Cash."))
            if journal.currency_id and journal.currency_id != journal.company_id.currency_id:
                raise ValidationError(self.env._(
                    "Petty cash is kept in the company currency (%(cur)s): remove the currency of %(name)s.",
                    cur=journal.company_id.currency_id.name, name=journal.name))
            if not journal.petty_cash_employee_id:
                raise ValidationError(self.env._("Select the employee holding the petty cash of %s.", journal.name))
            if journal.active and self.search_count([
                ('id', '!=', journal.id), ('is_petty_cash', '=', True),
                ('petty_cash_employee_id', '=', journal.petty_cash_employee_id.id),
                ('company_id', '=', journal.company_id.id),
            ], limit=1):
                raise ValidationError(self.env._(
                    "%s already holds an active petty cash journal in this company.",
                    journal.petty_cash_employee_id.name))
            if journal.default_account_id and self.search_count([
                ('id', '!=', journal.id), ('is_petty_cash', '=', True),
                ('default_account_id', '=', journal.default_account_id.id),
            ], limit=1):
                raise ValidationError(self.env._(
                    "Each petty cash holder needs its own cash account (%s is already used).",
                    journal.default_account_id.display_name))

    @api.constrains('is_petty_cash_owner', 'is_petty_cash', 'type')
    def _check_petty_cash_owner(self):
        for journal in self.filtered('is_petty_cash_owner'):
            if journal.is_petty_cash:
                raise ValidationError(self.env._(
                    "%s is a petty cash holder: it cannot also be the company owner account.", journal.name))
            if journal.type not in ('bank', 'cash'):
                raise ValidationError(self.env._(
                    "The company owner account must be a Bank or Cash journal (%s is not).", journal.name))

    @api.model
    def _petty_cash_owner_journals(self, company=None):
        """Bank/cash journals flagged as the company owner account."""
        return self.sudo().search([
            ('is_petty_cash_owner', '=', True), ('is_petty_cash', '=', False),
            ('company_id', '=', (company or self.env.company).id),
        ], order='sequence, id')

    @api.constrains('petty_cash_limit')
    def _check_petty_cash_limit(self):
        if any(j.petty_cash_limit < 0 for j in self):
            raise ValidationError(self.env._("The cash limit cannot be negative."))

    @api.model_create_multi
    def create(self, vals_list):
        journals = super().create(vals_list)
        journals.filtered('is_petty_cash')._petty_cash_setup_payment_methods()
        return journals

    def write(self, vals):
        res = super().write(vals)
        if vals.get('is_petty_cash') or 'default_account_id' in vals:
            self.filtered('is_petty_cash')._petty_cash_setup_payment_methods()
        return res

    def _petty_cash_setup_payment_methods(self):
        """Payments of a holder journal hit the holder cash account directly (no outstanding
        account): expenses, bill payments and transfers update the cash in hand at once."""
        for journal in self.sudo():
            if not journal.default_account_id:
                continue
            lines = journal.inbound_payment_method_line_ids | journal.outbound_payment_method_line_ids
            lines.filtered(lambda l: l.payment_account_id != journal.default_account_id).write(
                {'payment_account_id': journal.default_account_id.id})

    @api.model
    def _petty_cash_next_code(self, company):
        existing = set(self.sudo().with_context(active_test=False).search(
            [('company_id', '=', company.id), ('code', '=like', 'PC%')]).mapped('code'))
        for num in range(1, 1000):
            code = 'PC%02d' % num
            if code not in existing:
                return code
        raise UserError(self.env._("Cannot generate a free journal code for the petty cash holder."))

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _petty_cash_outbound_line(self):
        self.ensure_one()
        lines = self.sudo().outbound_payment_method_line_ids
        return (lines.filtered(lambda l: l.payment_method_id.code == 'manual')[:1] or lines[:1]).sudo(False)

    def _petty_cash_counterpart_account(self, direction):
        """Account used on the bank / cash journal side of a transfer, like a payment would."""
        self.ensure_one()
        journal = self.sudo()
        lines = journal.outbound_payment_method_line_ids if direction == 'outbound' \
            else journal.inbound_payment_method_line_ids
        line = lines.filtered(lambda l: l.payment_method_id.code == 'manual')[:1] or lines[:1]
        account = line.payment_account_id or journal.default_account_id
        if not account:
            raise UserError(self.env._("Journal %s has no default account.", journal.name))
        return account

    def _petty_cash_refresh(self):
        """Drop cached live figures (they are non-stored) before a business check."""
        self.env.flush_all()
        self.env['account.journal'].invalidate_model([
            fname for fname in self._fields if fname.startswith('petty_cash_')
            and self._fields[fname].compute == '_compute_petty_cash_figures'])

    def _petty_cash_check_can_spend(self, amount):
        self._petty_cash_refresh()
        for journal in self:
            if not journal.active:
                raise UserError(self.env._("The petty cash holder %s is archived.", journal.name))
            if journal.petty_cash_allow_negative:
                continue
            cur = journal.petty_cash_currency_id
            if cur.compare_amounts(amount, journal.petty_cash_balance) > 0:
                raise UserError(self.env._(
                    "Insufficient petty cash for %(name)s.\nCash in hand: %(bal)s — required: %(amt)s.\n"
                    "Send more funds first or allow a negative balance on the holder.",
                    name=journal.name, bal=cur.format(journal.petty_cash_balance), amt=cur.format(amount)))

    def _petty_cash_check_manager(self):
        if not self.env.su and not self.env.user.has_group(MANAGER_GROUP):
            raise UserError(self.env._("Only Petty Cash Managers can perform this action."))

    def _petty_cash_statement(self, date_from=False, date_to=False):
        """Posted movements of the holder with opening / closing and a running balance,
        in the holder currency (PDF statement)."""
        self.ensure_one()
        journal = self.sudo()
        Line = self.env['account.move.line'].sudo()
        amount_field = 'balance'
        domain = journal._petty_cash_line_domain()
        opening = 0.0
        if date_from:
            opening = sum(Line.search(domain + [('date', '<', date_from)]).mapped(amount_field))
            domain += [('date', '>=', date_from)]
        if date_to:
            domain += [('date', '<=', date_to)]
        labels = dict(PETTY_CASH_OPERATIONS)
        totals = defaultdict(float)
        running = opening
        lines = []
        for line in Line.search(domain, order='date, move_name, id'):
            amount = line[amount_field]
            running += amount
            operation = line.move_id.petty_cash_operation or 'other'
            totals[operation] += amount
            lines.append({
                'date': line.date,
                'reference': line.move_id.name,
                'type': labels.get(operation),
                'description': line.name or line.move_id.ref or '',
                'partner': line.partner_id.display_name or '',
                'cash_in': amount if amount > 0 else 0.0,
                'cash_out': -amount if amount < 0 else 0.0,
                'balance': running,
            })
        return {
            'journal': journal,
            'currency': journal.petty_cash_currency_id,
            'opening': opening,
            'closing': running,
            'received': totals['issue'],
            'spent': -(totals['expense'] + totals['purchase']),
            'returned': -totals['return'],
            'transfers': totals['transfer'],
            'other': totals['other'],
            'cash_in': sum(l['cash_in'] for l in lines),
            'cash_out': sum(l['cash_out'] for l in lines),
            'lines': lines,
        }

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _petty_cash_action(self, xmlid, domain=None, context=None, name=None):
        action = self.env['ir.actions.act_window']._for_xml_id(xmlid)
        if domain is not None:
            action['domain'] = domain
        action['context'] = context or {}
        if name:
            action['name'] = name
        return action

    def action_petty_cash_expenses(self):
        self.ensure_one()
        return self._petty_cash_action(
            'paseo_ms_petty_cash.action_petty_cash_expense', [('petty_cash_journal_id', '=', self.id)],
            {'petty_cash_mode': True, 'default_payment_mode': 'company_account',
             'default_employee_id': self.petty_cash_employee_id.id, 'default_petty_cash_journal_id': self.id})

    def action_petty_cash_ledger(self):
        self.ensure_one()
        return self._petty_cash_action(
            'paseo_ms_petty_cash.action_petty_cash_ledger',
            [('is_petty_cash_line', '=', True), ('journal_id', '=', self.id), ('parent_state', '=', 'posted')],
            name=self.env._("Ledger: %s", self.name))

    def action_petty_cash_transfers(self):
        self.ensure_one()
        return self._petty_cash_action(
            'paseo_ms_petty_cash.action_petty_cash_issue',
            [('journal_id', '=', self.id), ('petty_cash_operation', 'in', ('issue', 'return', 'transfer'))],
            name=self.env._("Transfers: %s", self.name))

    def action_petty_cash_send_funds(self):
        self._petty_cash_check_manager()
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._("Send Funds"),
            'res_model': 'paseo.petty.cash.fund.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_journal_ids': self.filtered('active').ids},
        }

    def action_petty_cash_transfer(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._("Transfer to Another Holder"),
            'res_model': 'paseo.petty.cash.transfer.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_source_journal_id': self.id},
        }

    def action_petty_cash_return(self):
        self.ensure_one()
        self._petty_cash_check_manager()
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._("Return Cash"),
            'res_model': 'paseo.petty.cash.return.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_journal_id': self.id},
        }

    def _petty_cash_new_expense(self, petty_type):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._("New Vendor Purchase") if petty_type == 'purchase' else self.env._("New Expense"),
            'res_model': 'hr.expense',
            'view_mode': 'form',
            'target': 'current',
            'context': {
                'petty_cash_mode': True,
                'default_payment_mode': 'company_account',
                'default_petty_cash_type': petty_type,
                'default_employee_id': self.petty_cash_employee_id.id,
                'default_petty_cash_journal_id': self.id,
            },
        }

    def action_petty_cash_new_expense(self):
        return self._petty_cash_new_expense('expense')

    def action_petty_cash_new_vendor_bill(self):
        self.ensure_one()
        self._petty_cash_check_manager()
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._("New Purchase Bill"),
            'res_model': 'account.move',
            'view_mode': 'form',
            'views': [(self.env.ref('account.view_move_form').id, 'form')],
            'target': 'current',
            'context': {'default_move_type': 'in_invoice',
                        'default_petty_cash_journal_ids': [(6, 0, [self.id])],
                        'default_company_id': self.company_id.id, 'petty_cash_bill': True},
        }

    def action_petty_cash_vendor_bills(self):
        self.ensure_one()
        return self._petty_cash_action(
            'paseo_ms_petty_cash.action_petty_cash_vendor_bills', [
                ('move_type', 'in', ('in_invoice', 'in_refund')), ('petty_cash_journal_ids', 'in', [self.id])],
            {'default_move_type': 'in_invoice', 'default_petty_cash_journal_ids': [(6, 0, [self.id])],
             'petty_cash_bill': True},
            name=self.env._("Purchase Bills: %s", self.name))

    def action_petty_cash_print_statement(self):
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._("Petty Cash Statement"),
            'res_model': 'paseo.petty.cash.statement.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_employee_ids': self.petty_cash_employee_id.ids,
                        'default_company_id': self.company_id.id},
        }

    def action_petty_cash_archive(self):
        self._petty_cash_check_manager()
        for journal in self:
            if not journal.petty_cash_currency_id.is_zero(journal.petty_cash_balance):
                raise UserError(self.env._(
                    "%(name)s still holds %(bal)s. Record a cash return before closing the holder.",
                    name=journal.name, bal=journal.petty_cash_currency_id.format(journal.petty_cash_balance)))
        self.sudo().action_archive()

    def action_petty_cash_unarchive(self):
        self._petty_cash_check_manager()
        self.sudo().action_unarchive()

# -*- coding: utf-8 -*-
from odoo import api, fields, models


class PettyCashHolderWizard(models.TransientModel):
    """Create a petty cash holder = a standard Cash journal (with its own cash account)
    linked to an employee. Runs as superuser so Petty Cash Managers do not need
    Accounting administrator rights."""
    _name = 'paseo.petty.cash.holder.wizard'
    _description = 'New Petty Cash Holder'

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    employee_id = fields.Many2one('hr.employee', string="Employee", required=True,
                                  domain="[('company_id', 'in', (False, company_id))]")
    name = fields.Char(string="Holder Name", compute='_compute_name', store=True, readonly=False, required=True, precompute=True)
    code = fields.Char(string="Short Code", help="Journal sequence prefix. Leave empty to generate one (PC01…).")
    limit = fields.Monetary(string="Cash Limit", help="0 = no limit")
    allow_negative = fields.Boolean(string="Allow Negative Balance")
    approver_id = fields.Many2one(
        'res.users', string="Approver", compute='_compute_approver', store=True, readonly=False, precompute=True,
        domain="[('share', '=', False)]",
        help="Saved as the standard 'Expense Approver' of the employee.")

    @api.depends('employee_id')
    def _compute_name(self):
        for wiz in self:
            wiz.name = self.env._("Petty Cash - %s", wiz.employee_id.name) if wiz.employee_id else False

    @api.depends('employee_id')
    def _compute_approver(self):
        for wiz in self:
            wiz.approver_id = wiz.employee_id.sudo().expense_manager_id or self.env.user

    def action_create(self):
        self.ensure_one()
        Journal = self.env['account.journal']
        Journal._petty_cash_check_manager()
        journal = Journal.sudo().create({
            'name': self.name,
            'type': 'cash',
            'code': (self.code or '').strip().upper() or Journal._petty_cash_next_code(self.company_id),
            'company_id': self.company_id.id,
            'is_petty_cash': True,
            'petty_cash_employee_id': self.employee_id.id,
            'petty_cash_limit': self.limit,
            'petty_cash_allow_negative': self.allow_negative,
        })
        if self.approver_id:
            self.employee_id.sudo().expense_manager_id = self.approver_id
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'account.journal',
            'res_id': journal.id,
            'view_mode': 'form',
            'views': [(self.env.ref('paseo_ms_petty_cash.view_petty_cash_holder_form').id, 'form')],
            'target': 'current',
        }

# -*- coding: utf-8 -*-
from odoo import fields, models


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    petty_cash_journal_ids = fields.One2many(
        'account.journal', 'petty_cash_employee_id', string="Petty Cash Holders",
        groups='paseo_ms_petty_cash.group_petty_cash_manager')
    petty_cash_balance = fields.Monetary(
        compute='_compute_petty_cash_balance', string="Petty Cash", currency_field='petty_cash_currency_id',
        groups='paseo_ms_petty_cash.group_petty_cash_manager')
    petty_cash_currency_id = fields.Many2one(
        'res.currency', related='company_id.currency_id', string="Petty Cash Currency",
        groups='paseo_ms_petty_cash.group_petty_cash_manager')

    def _compute_petty_cash_balance(self):
        for employee in self:
            employee.petty_cash_balance = sum(employee.sudo().petty_cash_journal_ids.mapped('petty_cash_balance'))

    def action_open_petty_cash(self):
        self.ensure_one()
        journal = self.sudo().petty_cash_journal_ids.filtered('active')[:1]
        if not journal:
            return {
                'type': 'ir.actions.act_window',
                'name': self.env._("New Cash Holder"),
                'res_model': 'paseo.petty.cash.holder.wizard',
                'view_mode': 'form',
                'target': 'new',
                'context': {'default_employee_id': self.id},
            }
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'account.journal',
            'res_id': journal.id,
            'view_mode': 'form',
            'views': [(self.env.ref('paseo_ms_petty_cash.view_petty_cash_holder_form').id, 'form')],
            'target': 'current',
        }

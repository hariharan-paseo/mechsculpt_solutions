# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools import date_utils

from ..models.account_journal import MANAGER_GROUP


class PettyCashStatementWizard(models.TransientModel):
    """Petty cash statement for a period, per employee (cash holder)."""
    _name = 'paseo.petty.cash.statement.wizard'
    _description = 'Petty Cash Statement'

    company_id = fields.Many2one('res.company', required=True, readonly=True, default=lambda self: self.env.company)
    is_manager = fields.Boolean(compute='_compute_is_manager')
    date_from = fields.Date(string="From", required=True,
                            default=lambda self: date_utils.start_of(fields.Date.context_today(self), 'month'))
    date_to = fields.Date(string="To", required=True, default=fields.Date.context_today)
    # hr.employee.public: readable by every user (holders print their own statement)
    employee_ids = fields.Many2many(
        'hr.employee.public', 'paseo_pc_statement_wizard_employee_rel', 'wizard_id', 'employee_id',
        string="Employees", default=lambda self: self._default_employees(),
        domain="[('company_id', 'in', (False, company_id))]",
        help="Cash holders to print. Leave empty to print every holder of the company.")
    include_closed = fields.Boolean(string="Include Closed Holders")
    journal_ids = fields.Many2many('account.journal', compute='_compute_journal_ids', string="Holders")
    holder_count = fields.Integer(compute='_compute_journal_ids')

    @api.depends_context('uid')
    def _compute_is_manager(self):
        self.is_manager = self.env.user.has_group(MANAGER_GROUP)

    @api.model
    def _default_employees(self):
        if self.env.user.has_group(MANAGER_GROUP):
            return False
        employees = self.env.user.employee_ids.filtered(lambda e: e.company_id == self.env.company)
        return self.env['hr.employee.public'].browse(employees.ids)

    @api.depends('employee_ids', 'company_id', 'include_closed')
    def _compute_journal_ids(self):
        for wiz in self:
            wiz.journal_ids = wiz._get_journals()
            wiz.holder_count = len(wiz.journal_ids)

    def _get_journals(self):
        self.ensure_one()
        domain = [('is_petty_cash', '=', True), ('company_id', '=', self.company_id.id)]
        if not self.env.user.has_group(MANAGER_GROUP):
            domain.append(('petty_cash_user_id', '=', self.env.uid))
        if self.employee_ids:
            domain.append(('petty_cash_employee_id', 'in', self.employee_ids.ids))
        Journal = self.env['account.journal'].sudo()
        if self.include_closed:
            Journal = Journal.with_context(active_test=False)
        return Journal.search(domain, order='name').sudo(False)

    def _check(self):
        self.ensure_one()
        if self.date_from > self.date_to:
            raise UserError(self.env._("The start date must be before the end date."))
        journals = self._get_journals()
        if not journals:
            raise UserError(self.env._("No petty cash holder found for the selected employees."))
        return journals

    def action_print(self):
        journals = self._check()
        # The ids must also travel inside ``data``: when a report action carries data,
        # the web client builds /report/pdf/<name>?options=...&context=... without the
        # ids in the path, so the report model cannot rely on ``docids`` alone.
        return self.env.ref('paseo_ms_petty_cash.action_report_petty_cash_statement').report_action(
            journals, data={
                'journal_ids': journals.ids,
                'date_from': fields.Date.to_string(self.date_from),
                'date_to': fields.Date.to_string(self.date_to),
            })

    def action_view_ledger(self):
        journals = self._check()
        action = self.env['ir.actions.act_window']._for_xml_id('paseo_ms_petty_cash.action_petty_cash_ledger')
        action['domain'] = [
            ('account_id', 'in', journals.sudo().default_account_id.ids), ('parent_state', '=', 'posted'),
            ('date', '>=', self.date_from), ('date', '<=', self.date_to),
        ]
        action['context'] = {'search_default_group_journal': 1}
        return action

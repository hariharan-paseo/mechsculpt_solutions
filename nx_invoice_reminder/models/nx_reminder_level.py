# -*- coding: utf-8 -*-
from odoo import api, fields, models


class NxReminderLevel(models.Model):
    _name = 'nx.reminder.level'
    _description = 'Payment Reminder Level'
    _order = 'days, id'

    name = fields.Char(required=True, translate=True)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    days = fields.Integer(string='Days After Due Date', required=True, default=7,
                          help="Invoices this many days past their due date, or more, get this reminder.")
    mail_template_id = fields.Many2one('mail.template', string='Email', required=True,
                                       domain=[('model', '=', 'nx.reminder')])
    attach_pdf = fields.Boolean(string='Attach Invoice PDFs', default=True)
    auto_send = fields.Boolean(string='Send Automatically',
                               help="Send this reminder as soon as it is prepared, without review.")

    _days_positive = models.Constraint('CHECK(days >= 0)', "The number of days cannot be negative.")


class NxReminderExclusion(models.Model):
    _name = 'nx.reminder.exclusion'
    _description = 'Customer Excluded from Payment Reminders'
    _order = 'partner_id'

    partner_id = fields.Many2one('res.partner', string='Customer', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    reason = fields.Char()

    _partner_unique = models.Constraint('UNIQUE(partner_id, company_id)', "This customer is already excluded.")

    @api.model
    def _nx_excluded(self, company):
        """Commercial partners that never get reminders in this company."""
        return self.search([('company_id', '=', company.id)]).partner_id.commercial_partner_id

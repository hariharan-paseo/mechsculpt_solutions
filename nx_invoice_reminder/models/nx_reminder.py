# -*- coding: utf-8 -*-
import logging
from collections import defaultdict
from datetime import timedelta
from dateutil.relativedelta import relativedelta
from odoo import SUPERUSER_ID, Command, _, api, fields, models

_logger = logging.getLogger(__name__)

OPEN_STATES = ('not_paid', 'partial')


class Accountmove(models.Model):
    _inherit = 'account.move'

    @api.depends('invoice_date')
    def _compute_invoice_date_due(self):
        for move in self:
            if move.is_invoice(include_receipts=True) and move.invoice_date:
                move.invoice_date_due = move.invoice_date + relativedelta(days=29)
            else:
                super(Accountmove, move)._compute_invoice_date_due()


class NxReminder(models.Model):
    _name = 'nx.reminder'
    _description = 'Payment Reminder'
    _inherit = ['mail.thread']
    _order = 'id desc'
    _check_company_auto = True

    name = fields.Char(compute='_compute_name', store=True)
    partner_id = fields.Many2one('res.partner', string='Customer', required=True, readonly=True, index=True,
                                 check_company=True)
    email = fields.Char(related='partner_id.email')
    company_id = fields.Many2one('res.company', required=True, readonly=True, default=lambda self: self.env.company)
    level_id = fields.Many2one('nx.reminder.level', string='Level', required=True, check_company=True)
    currency_id = fields.Many2one('res.currency', required=True, readonly=True)
    invoice_ids = fields.Many2many('account.move', 'nx_reminder_invoice_rel', 'reminder_id', 'move_id',
                                   string='Overdue Invoices', check_company=True,
                                   domain="[('move_type', '=', 'out_invoice'), ('state', '=', 'posted'), "
                                          "('commercial_partner_id', '=', partner_id), ('currency_id', '=', currency_id)]")
    invoice_count = fields.Integer(compute='_compute_amount_due', store=True, string='Invoices')
    amount_due = fields.Monetary(compute='_compute_amount_due', store=True, currency_field='currency_id')
    state = fields.Selection([('draft', 'To Send'), ('sent', 'Sent'), ('cancelled', 'Cancelled')],
                             default='draft', required=True, tracking=True, index=True)
    sent_date = fields.Datetime(readonly=True)
    preview = fields.Html(compute='_compute_preview', sanitize=False, string='Email Preview')

    @api.depends('level_id.name', 'partner_id.name')
    def _compute_name(self):
        for reminder in self:
            reminder.name = '%s - %s' % (reminder.level_id.name or '', reminder.partner_id.name or '')

    @api.depends('invoice_ids.amount_residual')
    def _compute_amount_due(self):
        for reminder in self:
            reminder.invoice_count = len(reminder.invoice_ids)
            reminder.amount_due = sum(reminder.invoice_ids.mapped('amount_residual'))

    @api.depends('level_id', 'invoice_ids')
    def _compute_preview(self):
        for reminder in self:
            template = reminder.level_id.mail_template_id
            reminder.preview = template._render_field('body_html', reminder.ids)[reminder.id] if (
                template and isinstance(reminder.id, int)) else False

    # ------------------------------------------------------------------
    # Preparing
    # ------------------------------------------------------------------

    @api.model
    def _cron_prepare(self):
        for company in self.env['res.company'].search([]):
            self.with_company(company)._nx_prepare(company)

    def action_prepare(self):
        """Prepare reminders now. A list header button: the selected rows, if any, are ignored."""
        reminders = self._nx_prepare(self.env.company)
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'success' if reminders else 'info',
                'message': _("%s reminders prepared.", len(reminders)) if reminders else _("No new overdue invoice to remind."),
                'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},
            },
        }

    @api.model
    def _nx_prepare(self, company):
        """Group overdue invoices into one reminder per customer and currency, at the highest level reached.

        An invoice is reminded once per level: it waits for the next level after that.
        :return: the new or completed draft reminders
        """
        levels = self.env['nx.reminder.level'].search([('company_id', '=', company.id)], order='days desc')
        if not levels:
            return self
        today = fields.Date.context_today(self)
        excluded = self.env['nx.reminder.exclusion']._nx_excluded(company)
        invoices = self.env['account.move'].search([
            ('company_id', '=', company.id),
            ('move_type', '=', 'out_invoice'),
            ('state', '=', 'posted'),
            ('payment_state', 'in', OPEN_STATES),
            ('invoice_date_due', '<=', today - timedelta(days=min(levels.mapped('days')))),
            ('commercial_partner_id', 'not in', excluded.ids),
        ])
        # a cancelled reminder counts too, or it would come back the next day
        reminded = defaultdict(lambda: -1)
        for reminder in self.search([('invoice_ids', 'in', invoices.ids)]):
            for invoice in reminder.invoice_ids:
                reminded[invoice.id] = max(reminded[invoice.id], reminder.level_id.days)
        groups = defaultdict(lambda: [self.env['account.move'], self.env['nx.reminder.level']])
        for invoice in invoices:
            overdue = (today - invoice.invoice_date_due).days
            level = next((level for level in levels if overdue >= level.days), None)
            if not level or reminded[invoice.id] >= level.days:
                continue
            group = groups[invoice.commercial_partner_id, invoice.currency_id]
            group[0] |= invoice
            if not group[1] or level.days > group[1].days:
                group[1] = level
        reminders = self
        for (partner, currency), (group_invoices, level) in groups.items():
            draft = self.search([('partner_id', '=', partner.id), ('currency_id', '=', currency.id),
                                 ('company_id', '=', company.id), ('state', '=', 'draft')], limit=1)
            if draft:
                draft.write({'invoice_ids': [Command.link(invoice.id) for invoice in group_invoices],
                             'level_id': level.id if level.days > draft.level_id.days else draft.level_id.id})
                reminders |= draft
            else:
                # whoever prepares the reminders does not follow them: no copy of every customer email
                reminders |= self.with_context(mail_create_nosubscribe=True).create({'partner_id': partner.id, 'currency_id': currency.id, 'company_id': company.id,
                                          'level_id': level.id, 'invoice_ids': [Command.set(group_invoices.ids)]})
        reminders.filtered(lambda reminder: reminder.level_id.auto_send)._nx_send()
        return reminders

    # ------------------------------------------------------------------
    # Sending
    # ------------------------------------------------------------------

    def action_send(self):
        sent, skipped = self.filtered(lambda reminder: reminder.state == 'draft')._nx_send()
        message = _("%s reminders sent.", len(sent))
        if skipped:
            message += ' ' + _("%(count)s skipped because the customer has no email: %(names)s.",
                               count=len(skipped), names=', '.join(skipped.partner_id.mapped('name')))
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {'type': 'warning' if skipped else 'success', 'message': message,
                       'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}},
        }

    def _nx_send(self):
        """Email each reminder to its customer and note it on the invoices. Return (sent, skipped)."""
        sent = skipped = self.browse()
        for reminder in self:
            # paid in the meantime: nothing to remind
            invoices = reminder.invoice_ids.filtered(lambda invoice: invoice.payment_state in OPEN_STATES)
            if not invoices:
                reminder.state = 'cancelled'
                continue
            if not reminder.partner_id.email:
                skipped |= reminder
                continue
            if invoices != reminder.invoice_ids:
                reminder.invoice_ids = invoices
            template = reminder.level_id.mail_template_id
            author = self.env.company.partner_id if self.env.uid == SUPERUSER_ID else self.env.user.partner_id
            reminder.message_post(
                body=template._render_field('body_html', reminder.ids)[reminder.id],
                subject=template._render_field('subject', reminder.ids)[reminder.id],
                partner_ids=reminder.partner_id.ids,
                author_id=author.id,
                attachments=reminder._nx_pdfs() if reminder.level_id.attach_pdf else [],
                message_type='comment',
                subtype_xmlid='mail.mt_comment',
            )
            for invoice in invoices:
                invoice.message_post(body=_("Payment reminder \"%(level)s\" sent to %(email)s.",
                                            level=reminder.level_id.name, email=reminder.partner_id.email),
                                     subtype_xmlid='mail.mt_note')
            reminder.write({'state': 'sent', 'sent_date': fields.Datetime.now()})
            sent |= reminder
        return sent, skipped

    def _nx_pdfs(self):
        """The invoice PDFs, as (name, content). A missing PDF tool does not block the reminder."""
        self.ensure_one()
        pdfs = []
        for invoice in self.invoice_ids:
            try:
                content, _type = self.env['ir.actions.report']._render_qweb_pdf('account.account_invoices', invoice.ids)
                pdfs.append(('%s.pdf' % (invoice.name or 'invoice').replace('/', '_'), content))
            except Exception as e:  # noqa: BLE001 - send the reminder without this attachment
                _logger.warning("Overdue Invoice Reminders: no PDF for %s: %s", invoice.name, e)
        return pdfs

    def action_cancel(self):
        self.filtered(lambda reminder: reminder.state == 'draft').write({'state': 'cancelled'})

    def action_reset(self):
        self.filtered(lambda reminder: reminder.state == 'cancelled').write({'state': 'draft'})

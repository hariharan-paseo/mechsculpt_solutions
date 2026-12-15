# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from ..models.account_journal import MANAGER_GROUP


class PettyCashStatementReport(models.AbstractModel):
    _name = 'report.paseo_ms_petty_cash.report_petty_cash_statement'
    _description = 'Petty Cash Statement Report'

    @api.model
    def _resolve_docids(self, docids, data):
        """Return the ids of the holder journals to print.

        The web client only puts the record ids in the report URL when the report
        action carries no ``data`` (see ``getReportUrl`` in web/.../reports/utils.js).
        The statement wizard always sends ``date_from``/``date_to``, so the report
        controller calls us with ``docids=None`` and the ids travel in ``data`` and in
        ``active_ids`` instead.  Without this fallback ``docs`` is empty, the
        ``t-foreach`` in the template renders nothing and the PDF comes out blank.
        """
        if docids:
            return [int(i) for i in docids]
        ids = data.get('journal_ids') or data.get('ids') or data.get('active_ids')
        if not ids:
            ctx = data.get('context') or {}
            ids = ctx.get('active_ids') or self.env.context.get('active_ids')
        return [int(i) for i in ids or []]

    @api.model
    def _get_report_values(self, docids, data=None):
        data = data or {}
        journals = self.env['account.journal'].browse(self._resolve_docids(docids, data))
        if not self.env.su and not self.env.user.has_group(MANAGER_GROUP) \
                and journals.sudo().filtered(lambda j: j.petty_cash_user_id != self.env.user):
            raise AccessError(self.env._("You can only print your own petty cash statement."))
        journals = journals.sudo().filtered('is_petty_cash')
        if not journals:
            raise UserError(self.env._("No petty cash holder to print."))
        date_from = fields.Date.to_date(data.get('date_from')) or False
        date_to = fields.Date.to_date(data.get('date_to')) or False
        return {
            'doc_ids': journals.ids,
            'doc_model': 'account.journal',
            'docs': journals,
            'date_from': date_from,
            'date_to': date_to,
            'statements': {j.id: j._petty_cash_statement(date_from, date_to) for j in journals},
        }

import base64
import io
import re

import xlsxwriter
from xlsxwriter.utility import xl_col_to_name

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools import format_amount
from odoo.tools.misc import format_date, format_datetime

from .crm_dashboard import PERIODS, company_totals, rate_tone
from .target_report import TONE_COLORS, XL_BORDER, XL_ORANGE, XL_ORANGE_SOFT, XL_TEXT

ROW_LIMIT = 2000  # max detail rows (deals / pipeline) in one report
COMPANY_MONEY = ('sales', 'invoiced', 'collected', 'due', 'expenses')


class PaseoCrmReportWizard(models.TransientModel):
    _name = 'paseo.crm.report.wizard'
    _description = 'Paseo CRM Report'

    # ------------------------------------------------------------------
    # Filters (same meaning as on the CRM Dashboard)
    # ------------------------------------------------------------------
    company_ids = fields.Many2many(
        'res.company', 'paseo_crm_report_wizard_company_rel', 'wizard_id', 'company_id',
        string='Companies', default=lambda self: self.env.companies,
        help='Leave empty to use every company selected in the company switcher.')
    employee_id = fields.Many2one(
        'hr.employee', string='Sales Person', domain="[('is_crm_salesperson', '=', True)]",
        help='Leave empty for all sales persons.')
    team_id = fields.Many2one('crm.team', string='Sales Team')
    period = fields.Selection(PERIODS, default='this_month', required=True)
    date_from = fields.Date(string='From')
    date_to = fields.Date(string='To')
    only_from_leads = fields.Boolean(string='Only sales from RFQs', default=True)

    # ------------------------------------------------------------------
    # Sections
    # ------------------------------------------------------------------
    include_summary = fields.Boolean('Summary (key figures)', default=True)
    include_salespersons = fields.Boolean('Sales Person Summary', default=True)
    include_companies = fields.Boolean('By Company', default=True)
    include_lost_reasons = fields.Boolean('Lost Reasons', default=True)
    include_deals = fields.Boolean('Won / Lost Deals', default=True)
    include_pipeline = fields.Boolean('Open Pipeline', default=True)

    period_label = fields.Char(compute='_compute_period_label')

    xlsx_file = fields.Binary('Excel File', readonly=True, attachment=True)
    xlsx_filename = fields.Char(readonly=True)

    @api.depends('period', 'date_from', 'date_to')
    def _compute_period_label(self):
        for wizard in self:
            wizard.period_label = wizard._paseo_dashboard().period_label

    @api.onchange('period')
    def _onchange_period(self):
        if self.period != 'custom':
            dashboard = self._paseo_dashboard()
            self.date_from, self.date_to = dashboard.date_from, dashboard.date_to

    # ------------------------------------------------------------------
    # Data
    # ------------------------------------------------------------------
    def _paseo_dashboard(self):
        """In-memory CRM dashboard with the wizard filters (nothing is written)."""
        self.ensure_one()
        vals = {
            'user_id': self.env.uid,
            'company_ids': [(6, 0, self.company_ids.ids)],
            'employee_id': self.employee_id.id,
            'team_id': self.team_id.id,
            'period': self.period or 'this_month',
            'sales_source': 'rfq' if self.only_from_leads else 'all',
        }
        dashboard = self.env['paseo.crm.dashboard'].new(vals)
        if self.period == 'custom':
            dashboard.date_from, dashboard.date_to = self.date_from, self.date_to
        return dashboard

    def _paseo_check_sections(self):
        if not any((self.include_summary, self.include_salespersons, self.include_companies, self.include_lost_reasons,
                    self.include_deals, self.include_pipeline)):
            raise UserError(self.env._('Select at least one section to include in the report.'))

    def _paseo_payload(self):
        self.ensure_one()
        dashboard = self._paseo_dashboard()._paseo_ctx()  # selected companies only
        kpis = dashboard._paseo_get_kpi_values()
        comparison = dashboard._paseo_period_comparison(kpis['sale_amount'])
        payload = {
            'dashboard': dashboard,
            'currency': dashboard.env.company.currency_id,
            'kpis': kpis,
            'comparison': comparison,
            'average_deal': kpis['won_revenue'] / kpis['won_count'] if kpis['won_count'] else 0.0,
            'average_days': dashboard._paseo_average_days_open(),
            'collected_rate': kpis['invoice_paid_amount'] / kpis['invoice_amount'] if kpis['invoice_amount'] else 0.0,
            'period_label': dashboard.period_label,
            'company_names': ', '.join(dashboard.env.companies.mapped('name')),
            'employee_name': dashboard._paseo_employee().name or self.env._('All'),
            'team_name': self.team_id.name or self.env._('All'),
            'source_label': self.env._('Only sales from RFQs') if self.only_from_leads else self.env._('All sales'),
            'generated_on': format_datetime(self.env, fields.Datetime.now()),
            'generated_by': self.env.user.name,
            'salespersons': dashboard._paseo_salesperson_rows() if self.include_salespersons else [],
            'companies': dashboard._paseo_company_rows()
            if self.include_companies and len(self.env.user._get_company_ids()) > 1 else [],
            'lost_reasons': (dashboard._paseo_lost_reason_rows() or []) if self.include_lost_reasons else [],
            'deals': dashboard._paseo_closed_deals(limit=ROW_LIMIT).sudo() if self.include_deals
            else self.env['crm.lead'],
            'pipeline': dashboard._paseo_open_opportunities(limit=ROW_LIMIT).sudo() if self.include_pipeline
            else self.env['crm.lead'],
        }
        return payload

    def _paseo_filename(self, extension):
        label = re.sub(r'[^\w\-]+', '_', self.period_label or 'report').strip('_')
        return 'CRM_Report_%s.%s' % (label, extension)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def action_download_xlsx(self):
        self.ensure_one()
        self._paseo_check_sections()
        content = self._paseo_build_xlsx(self._paseo_payload())
        self.write({'xlsx_file': base64.b64encode(content).decode(),
                    'xlsx_filename': self._paseo_filename('xlsx')})
        return {
            'type': 'ir.actions.act_url',
            'url': '/web/content/?model=%s&id=%s&field=xlsx_file&filename_field=xlsx_filename&download=true'
                   % (self._name, self.id),
            'target': 'self',
        }

    def action_download_pdf(self):
        self.ensure_one()
        self._paseo_check_sections()
        return self.env.ref('paseo_ms_target.action_report_paseo_crm').report_action(self)

    # ------------------------------------------------------------------
    # Key figures (one list used by both Excel and PDF)
    # ------------------------------------------------------------------
    def _paseo_key_figures(self, payload):
        """[(group, [(label, value, kind)])] with kind in money / int / pct / text."""
        _ = self.env._
        k, comparison = payload['kpis'], payload['comparison']
        if comparison and comparison['change'] is not None:
            change = '%s %.1f%%' % ('↑' if comparison['change'] >= 0 else '↓', abs(comparison['change'] * 100.0))
        elif comparison and comparison['current']:
            change = _('↑ New sales')
        else:
            change = '—'
        return [
            (_('Pipeline'), [
                (_('RFQs generated'), k['lead_total_count'], 'int'),
                (_('Opportunities'), k['opportunity_count'], 'int'),
                (_('Unqualified leads'), k['lead_count'], 'int'),
                (_('In progress'), k['open_count'], 'int'),
                (_('Open pipeline value'), k['pipeline_revenue'], 'money'),
                (_('Won'), k['won_count'], 'int'),
                (_('Won value'), k['won_revenue'], 'money'),
                (_('Lost'), k['lost_count'], 'int'),
                (_('Conversion (won / generated)'), k['conversion_rate'], 'pct'),
                (_('Win rate (won / closed)'), k['win_rate'], 'pct'),
                (_('Average deal size'), payload['average_deal'], 'money'),
                (_('Average age of open RFQs (days)'), round(payload['average_days'], 1), 'int'),
            ]),
            (_('Sales'), [
                (_('Open quotations'), k['quotation_count'], 'int'),
                (_('Open quotation value'), k['quotation_amount'], 'money'),
                (_('Confirmed orders'), k['sale_count'], 'int'),
                (_('Confirmed sales'), k['sale_amount'], 'money'),
                (_('Previous period sales'), comparison['previous'] if comparison else 0.0, 'money'),
                (_('Change vs previous period'), change, 'text'),
            ]),
            (_('Invoices'), [
                (_('Customer invoices'), k['invoice_count'], 'int'),
                (_('Credit notes'), k['refund_count'], 'int'),
                (_('Invoiced (net, incl. tax)'), k['invoice_amount'], 'money'),
                (_('Collected'), k['invoice_paid_amount'], 'money'),
                (_('Outstanding'), k['invoice_due_amount'], 'money'),
                (_('Collected % of invoiced'), payload['collected_rate'], 'pct'),
                (_('Paid invoices'), k['invoice_paid_count'], 'int'),
            ]),
            (_('Expenses'), [
                (_('Expenses'), k['expense_count'], 'int'),
                (_('Claimed (not refused)'), k['expense_amount'], 'money'),
                (_('Approved / paid'), k['expense_approved_amount'], 'money'),
                (_('Waiting approval'), k['expense_to_approve_count'], 'int'),
                (_('Refused'), k['expense_refused_count'], 'int'),
            ]),
        ]

    # ------------------------------------------------------------------
    # PDF values (pre-formatted strings for the QWeb template)
    # ------------------------------------------------------------------
    def _paseo_pdf_values(self):
        self.ensure_one()
        payload = self._paseo_payload()
        currency, k = payload['currency'], payload['kpis']
        dashboard = payload['dashboard']
        money = lambda amount, cur=currency: format_amount(self.env, amount or 0.0, cur)  # noqa: E731
        pct = lambda rate: '%.0f%%' % ((rate or 0.0) * 100.0)  # noqa: E731
        bar = lambda rate: min(max((rate or 0.0) * 100.0, 0.0), 100.0)  # noqa: E731
        _ = self.env._

        def fmt(value, kind):
            return {'money': money, 'pct': pct}.get(kind, str)(value)

        comparison = payload['comparison']
        if comparison and comparison['change'] is not None:
            trend = '%s %.1f%% %s' % ('↑' if comparison['change'] >= 0 else '↓',
                                      abs(comparison['change'] * 100.0), _('vs previous period'))
            trend_up = comparison['change'] >= 0
        else:
            trend, trend_up = (_('↑ New sales vs previous period') if comparison and comparison['current']
                               else '—'), True
        values = dict(payload)
        values['glance'] = {
            'sales': money(k['sale_amount']),
            'orders': k['sale_count'],
            'trend': trend,
            'trend_up': trend_up,
            'stats': [
                (_('Conversion'), pct(k['conversion_rate']), TONE_COLORS[rate_tone(k['conversion_rate'])],
                 _('%(won)s won of %(total)s RFQs', won=k['won_count'], total=k['lead_total_count'])),
                (_('Win Rate'), pct(k['win_rate']), TONE_COLORS[rate_tone(k['win_rate'])],
                 _('%(won)s won · %(lost)s lost', won=k['won_count'], lost=k['lost_count'])),
                (_('Collected'), pct(payload['collected_rate']), TONE_COLORS[rate_tone(payload['collected_rate'])],
                 _('%s outstanding', money(k['invoice_due_amount']))),
                (_('Avg. Deal'), money(payload['average_deal']), '#6f42c1',
                 _('Open RFQs ≈ %s day(s) old', round(payload['average_days']))),
            ],
        }
        values['key_figures'] = [
            (group, [(label, fmt(value, kind)) for label, value, kind in items])
            for group, items in self._paseo_key_figures(payload)
        ]

        rows = payload['salespersons']
        values['salesperson_rows'] = [{
            'rank': rank, 'name': r['name'], 'leads': r['leads'], 'won': r['won'], 'lost': r['lost'],
            'win_rate': pct(r['win_rate']), 'win_bar': bar(r['win_rate']),
            'win_color': TONE_COLORS[rate_tone(r['win_rate'])],
            'orders': r['orders'], 'sales': money(r['sales']), 'invoiced': money(r['invoiced']),
            'expenses': money(r['expenses']),
        } for rank, r in enumerate(rows, 1)]
        won, lost = sum(r['won'] for r in rows), sum(r['lost'] for r in rows)
        values['salesperson_total'] = {
            'leads': sum(r['leads'] for r in rows), 'won': won, 'lost': lost,
            'win_rate': pct(won / (won + lost) if won + lost else 0.0),
            'orders': sum(r['orders'] for r in rows), 'sales': money(sum(r['sales'] for r in rows)),
            'invoiced': money(sum(r['invoiced'] for r in rows)), 'expenses': money(sum(r['expenses'] for r in rows)),
        }

        # By Company: each company in its own currency, one total per currency
        values['company_rows'] = [{
            'name': r['name'], 'leads': r['leads'], 'won': r['won'], 'lost': r['lost'],
            'win_rate': pct(r['win_rate']), 'orders': r['orders'], 'sales': money(r['sales'], r['currency']),
            'invoiced': money(r['invoiced'], r['currency']), 'collected': money(r['collected'], r['currency']),
            'due': money(r['due'], r['currency']), 'expenses': money(r['expenses'], r['currency']),
        } for r in payload['companies']]
        ctotals = company_totals(payload['companies'], currency)
        values['company_totals'] = [{
            'label': _('Total') if len(ctotals) == 1 else _('Total %s', t['currency'].name),
            'leads': t['leads'], 'won': t['won'], 'lost': t['lost'], 'win_rate': pct(t['win_rate']),
            'sales': money(t['sales'], t['currency']), 'invoiced': money(t['invoiced'], t['currency']),
            'collected': money(t['collected'], t['currency']), 'due': money(t['due'], t['currency']),
            'expenses': money(t['expenses'], t['currency']),
        } for t in ctotals]

        values['lost_rows'] = [{
            'label': r['label'], 'count': r['count'], 'share': pct(r['share']), 'bar': bar(r['share']),
            'revenue': money(r['revenue']),
        } for r in payload['lost_reasons']]

        values['deal_rows'] = [{
            'name': lead.name or '', 'customer': lead.partner_id.name or '',
            'salesperson': lead.sales_employee_id.name or '' if 'sales_employee_id' in lead._fields else '',
            'won': lead.won_status == 'won', 'status': _('Won') if lead.won_status == 'won' else _('Lost'),
            'revenue': money(dashboard._paseo_lead_amount(lead)),
            'date': format_date(self.env, (lead.date_closed or lead.write_date).date())
            if (lead.date_closed or lead.write_date) else '',
        } for lead in payload['deals']]

        today = fields.Date.context_today(self)
        values['pipeline_rows'] = [{
            'name': lead.name or '', 'customer': lead.partner_id.name or '',
            'salesperson': lead.sales_employee_id.name or '' if 'sales_employee_id' in lead._fields else '',
            'stage': lead.stage_id.name or '', 'revenue': money(dashboard._paseo_lead_amount(lead)),
            'probability': '%.0f%%' % (lead.probability or 0.0),
            'age': max((today - lead.create_date.date()).days, 0) if lead.create_date else '',
        } for lead in payload['pipeline']]
        values['pipeline_total'] = money(sum(dashboard._paseo_lead_amount(lead) for lead in payload['pipeline']))
        values['row_limit'] = ROW_LIMIT
        return values

    # ------------------------------------------------------------------
    # Excel
    # ------------------------------------------------------------------
    def _paseo_build_xlsx(self, payload):
        self.ensure_one()
        _ = self.env._
        currency, dashboard = payload['currency'], payload['dashboard']
        money_fmt = self.env['paseo.target.report.wizard']._paseo_xlsx_money_format(currency)
        buffer = io.BytesIO()
        book = xlsxwriter.Workbook(buffer, {'in_memory': True})

        base = {'font_name': 'Calibri', 'font_size': 10, 'font_color': XL_TEXT, 'valign': 'vcenter'}
        cell = {'border': 1, 'border_color': '#F5EADC'}
        tot = {'bold': True, 'bg_color': XL_ORANGE_SOFT, 'border': 1, 'border_color': XL_BORDER,
               'font_color': '#78350F'}
        fmt = lambda **kw: book.add_format(dict(base, **kw))  # noqa: E731
        f = {
            'title': fmt(bold=True, font_size=16, font_color='#78350F'),
            'subtitle': fmt(font_color='#9A5B1A'),
            'label': fmt(bold=True, font_color='#9A5B1A'),
            'value': fmt(),
            'head': fmt(bold=True, font_color='#92400E', bg_color=XL_ORANGE_SOFT, border=1,
                        border_color=XL_BORDER, text_wrap=True),
            'group': fmt(bold=True, font_color='#FFFFFF', bg_color=XL_ORANGE, border=1, border_color=XL_ORANGE),
            'text': fmt(**cell),
            'bold': fmt(bold=True, **cell),
            'int': fmt(num_format='0', align='center', **cell),
            'num': fmt(num_format='#,##0.0', align='center', **cell),
            'money': fmt(num_format=money_fmt, **cell),
            'pct': fmt(num_format='0.0%', **cell),
            'date': fmt(num_format='dd/mm/yyyy', align='center', **cell),
            'won': fmt(bold=True, align='center', bg_color='#DCFCE7', font_color='#15803D', **cell),
            'lost': fmt(bold=True, align='center', bg_color='#FEE2E2', font_color='#DC2626', **cell),
            'tot_text': fmt(**tot),
            'tot_int': fmt(num_format='0', align='center', **tot),
            'tot_money': fmt(num_format=money_fmt, **tot),
            'tot_pct': fmt(num_format='0.0%', **tot),
            'empty': fmt(italic=True, font_color='#9296A5'),
            'note': fmt(italic=True, font_color='#78716C', text_wrap=True, valign='top'),
        }
        kind_fmt = {'money': f['money'], 'int': f['int'], 'pct': f['pct'], 'text': f['bold']}

        def header_block(sheet, title, width):
            sheet.merge_range(0, 0, 0, width - 1, title, f['title'])
            sheet.merge_range(1, 0, 1, width - 1, payload['period_label'] or '', f['subtitle'])
            info = [
                (_('Companies'), payload['company_names']),
                (_('Sales Person'), payload['employee_name']),
                (_('Sales Team'), payload['team_name']),
                (_('Source'), payload['source_label']),
                (_('Currency'), currency.name),
                (_('Generated'), '%s · %s' % (payload['generated_on'], payload['generated_by'])),
            ]
            row = 3
            for label, value in info:
                sheet.merge_range(row, 0, row, 1, label, f['label'])
                sheet.merge_range(row, 2, row, max(width - 1, 3), value or '', f['value'])
                row += 1
            return row + 1

        def table_head(sheet, row, headers, widths):
            for col, (label, width) in enumerate(zip(headers, widths)):
                sheet.write(row, col, label, f['head'])
                sheet.set_column(col, col, width)
            sheet.set_row(row, 28)
            return row + 1

        def data_bar(sheet, first, last, col, color='#34C38F'):
            sheet.conditional_format(first, col, last, col, {
                'type': 'data_bar', 'bar_color': color, 'bar_solid': True,
                'min_type': 'num', 'min_value': 0, 'max_type': 'num', 'max_value': 1})

        # ---------------- Summary ----------------
        if self.include_summary:
            ws = book.add_worksheet(_('Summary'))
            ws.hide_gridlines(2)
            ws.set_column(0, 1, 18)
            ws.set_column(2, 3, 22)
            row = header_block(ws, _('CRM Report'), 4)
            for group, items in self._paseo_key_figures(payload):
                ws.merge_range(row, 0, row, 3, group, f['group'])
                row += 1
                for label, value, kind in items:
                    ws.merge_range(row, 0, row, 1, label, f['bold'])
                    ws.merge_range(row, 2, row, 3, '', kind_fmt[kind])
                    ws.write(row, 2, value, kind_fmt[kind])
                    row += 1
                row += 1
            ws.merge_range(row, 0, row + 2, 3, _(
                'Conversion = won / RFQs generated; win rate = won / (won + lost). Sales are confirmed orders '
                'incl. tax; the Sales Person sheet uses untaxed amounts. Amounts in the currency of the '
                'current company.'), f['note'])

        # ---------------- Sales persons ----------------
        if self.include_salespersons:
            ws = book.add_worksheet(_('Sales Persons'))
            headers = [_('Rank'), _('Sales Person'), _('RFQs'), _('Won'), _('Lost'), _('Conversion'),
                       _('Win Rate'), _('Orders'), _('Sales (untaxed)'), _('Invoices'), _('Invoiced'), _('Expenses')]
            row = header_block(ws, _('Sales Person Summary'), len(headers))
            rows = payload['salespersons']
            if not rows:
                ws.write(row, 0, _('No data for the selected period.'), f['empty'])
            else:
                head_row = row
                row = table_head(ws, row, headers, [7, 26, 9, 9, 9, 12, 11, 9, 18, 10, 18, 16])
                first = row
                for rank, r in enumerate(rows, 1):
                    n = row + 1
                    ws.write(row, 0, rank, f['int'])
                    ws.write(row, 1, r['name'], f['bold'])
                    for col, key in ((2, 'leads'), (3, 'won'), (4, 'lost'), (7, 'orders'), (9, 'invoices')):
                        ws.write(row, col, r[key], f['int'])
                    ws.write_formula(row, 5, '=IF(C%d=0,0,D%d/C%d)' % (n, n, n), f['pct'], r['conversion'])
                    ws.write_formula(row, 6, '=IF(D%d+E%d=0,0,D%d/(D%d+E%d))' % (n, n, n, n, n), f['pct'],
                                     r['win_rate'])
                    for col, key in ((8, 'sales'), (10, 'invoiced'), (11, 'expenses')):
                        ws.write(row, col, r[key], f['money'])
                    row += 1
                last, n = row - 1, row + 1
                sums = {key: sum(r[key] for r in rows) for key in
                        ('leads', 'won', 'lost', 'orders', 'invoices', 'sales', 'invoiced', 'expenses')}
                ws.write(row, 0, '', f['tot_text'])
                ws.write(row, 1, _('Total'), f['tot_text'])
                for col, key in ((2, 'leads'), (3, 'won'), (4, 'lost'), (7, 'orders'), (9, 'invoices')):
                    letter = chr(ord('A') + col)
                    ws.write_formula(row, col, '=SUM(%s%d:%s%d)' % (letter, first + 1, letter, last + 1),
                                     f['tot_int'], sums[key])
                for col, key in ((8, 'sales'), (10, 'invoiced'), (11, 'expenses')):
                    letter = chr(ord('A') + col)
                    ws.write_formula(row, col, '=SUM(%s%d:%s%d)' % (letter, first + 1, letter, last + 1),
                                     f['tot_money'], sums[key])
                ws.write_formula(row, 5, '=IF(C%d=0,0,D%d/C%d)' % (n, n, n), f['tot_pct'],
                                 sums['won'] / sums['leads'] if sums['leads'] else 0.0)
                closed = sums['won'] + sums['lost']
                ws.write_formula(row, 6, '=IF(D%d+E%d=0,0,D%d/(D%d+E%d))' % (n, n, n, n, n), f['tot_pct'],
                                 sums['won'] / closed if closed else 0.0)
                data_bar(ws, first, last, 6)
                ws.autofilter(head_row, 0, last, len(headers) - 1)
                ws.freeze_panes(head_row + 1, 2)

        # ---------------- By company (each company in its own currency) ----------------
        if self.include_companies and payload['companies']:
            ws = book.add_worksheet(_('By Company'))
            headers = [_('Company'), _('Currency'), _('RFQs'), _('Won'), _('Lost'), _('Win Rate'), _('Orders'),
                       _('Confirmed Sales'), _('Invoiced'), _('Collected'), _('Outstanding'), _('Expenses')]
            row = header_block(ws, _('By Company'), len(headers))
            crows = payload['companies']
            head_row = row
            row = table_head(ws, row, headers, [30, 10, 9, 9, 9, 11, 9, 18, 18, 18, 18, 16])
            money_cols = ((7, 'sales'), (8, 'invoiced'), (9, 'collected'), (10, 'due'), (11, 'expenses'))
            int_cols = ((2, 'leads'), (3, 'won'), (4, 'lost'), (6, 'orders'))
            cur_formats = {}

            def cur_fmt(cur, total=False):
                if (cur.id, total) not in cur_formats:
                    style = dict(base, border=1, num_format=self.env['paseo.target.report.wizard']
                                 ._paseo_xlsx_money_format(cur))
                    style.update(dict(bold=True, bg_color=XL_ORANGE_SOFT, border_color=XL_BORDER,
                                      font_color='#78350F') if total else dict(border_color='#F5EADC'))
                    cur_formats[(cur.id, total)] = book.add_format(style)
                return cur_formats[(cur.id, total)]

            first = row
            for r in crows:
                n = row + 1
                ws.write(row, 0, r['name'], f['bold'])
                ws.write(row, 1, r['currency'].name, f['text'])
                for col, key in int_cols:
                    ws.write(row, col, r[key], f['int'])
                ws.write_formula(row, 5, '=IF(D%d+E%d=0,0,D%d/(D%d+E%d))' % (n, n, n, n, n), f['pct'], r['win_rate'])
                for col, key in money_cols:
                    ws.write(row, col, r[key], cur_fmt(r['currency']))
                row += 1
            last = row - 1
            data_bar(ws, first, last, 5)
            ctotals = company_totals(crows, currency)
            for t in ctotals:
                n = row + 1
                cur = t['currency']
                ws.write(row, 0, _('Total') if len(ctotals) == 1 else _('Total %s', cur.name), f['tot_text'])
                ws.write(row, 1, cur.name, f['tot_text'])
                for col, key in int_cols + money_cols:
                    letter = xl_col_to_name(col)
                    ws.write_formula(row, col, '=SUMIF(B%d:B%d,"%s",%s%d:%s%d)' % (
                        first + 1, last + 1, cur.name, letter, first + 1, letter, last + 1),
                        cur_fmt(cur, True) if key in COMPANY_MONEY else f['tot_int'], t[key])
                ws.write_formula(row, 5, '=IF(D%d+E%d=0,0,D%d/(D%d+E%d))' % (n, n, n, n, n), f['tot_pct'],
                                 t['win_rate'])
                row += 1
            ws.freeze_panes(head_row + 1, 1)

        # ---------------- Lost reasons ----------------
        if self.include_lost_reasons:
            ws = book.add_worksheet(_('Lost Reasons'))
            headers = [_('Reason'), _('Lost Leads'), _('Share'), _('Expected Revenue')]
            row = header_block(ws, _('Why We Lost'), len(headers))
            rows = payload['lost_reasons']
            if not rows:
                ws.write(row, 0, _('No lost leads for this period.'), f['empty'])
            else:
                row = table_head(ws, row, headers, [36, 12, 12, 20])
                first = row
                total = sum(r['count'] for r in rows)
                for r in rows:
                    ws.write(row, 0, r['label'], f['bold'])
                    ws.write(row, 1, r['count'], f['int'])
                    ws.write(row, 2, r['share'], f['pct'])
                    ws.write(row, 3, r['revenue'], f['money'])
                    row += 1
                last = row - 1
                ws.write(row, 0, _('Total'), f['tot_text'])
                ws.write_formula(row, 1, '=SUM(B%d:B%d)' % (first + 1, last + 1), f['tot_int'], total)
                ws.write(row, 2, 1 if total else 0, f['tot_pct'])
                ws.write_formula(row, 3, '=SUM(D%d:D%d)' % (first + 1, last + 1), f['tot_money'],
                                 sum(r['revenue'] for r in rows))
                data_bar(ws, first, last, 2, '#E5484D')

        # ---------------- Won / lost deals ----------------
        if self.include_deals:
            ws = book.add_worksheet(_('Won-Lost Deals'))
            headers = [_('Opportunity'), _('Customer'), _('Sales Person'), _('Status'), _('Expected Revenue'),
                       _('Closed On')]
            row = header_block(ws, _('Won / Lost Deals'), len(headers))
            deals = payload['deals']
            if not deals:
                ws.write(row, 0, _('No won or lost deals in this period.'), f['empty'])
            else:
                head_row = row
                row = table_head(ws, row, headers, [34, 26, 22, 10, 18, 12])
                for lead in deals:
                    is_won = lead.won_status == 'won'
                    closed = lead.date_closed or lead.write_date
                    ws.write(row, 0, lead.name or '', f['bold'])
                    ws.write(row, 1, lead.partner_id.name or '', f['text'])
                    ws.write(row, 2, lead.sales_employee_id.name or '' if 'sales_employee_id' in lead._fields
                             else '', f['text'])
                    ws.write(row, 3, _('Won') if is_won else _('Lost'), f['won'] if is_won else f['lost'])
                    ws.write(row, 4, dashboard._paseo_lead_amount(lead), f['money'])
                    if closed:
                        ws.write_datetime(row, 5, closed.date(), f['date'])
                    else:
                        ws.write(row, 5, '', f['text'])
                    row += 1
                ws.autofilter(head_row, 0, row - 1, len(headers) - 1)
                ws.freeze_panes(head_row + 1, 1)

        # ---------------- Open pipeline ----------------
        if self.include_pipeline:
            ws = book.add_worksheet(_('Open Pipeline'))
            headers = [_('Opportunity'), _('Customer'), _('Sales Person'), _('Stage'), _('Expected Revenue'),
                       _('Probability'), _('Created On'), _('Age (days)')]
            row = header_block(ws, _('Open Pipeline'), len(headers))
            pipeline = payload['pipeline']
            if not pipeline:
                ws.write(row, 0, _('No open opportunities.'), f['empty'])
            else:
                head_row = row
                row = table_head(ws, row, headers, [34, 26, 22, 18, 18, 11, 12, 10])
                first = row
                today = fields.Date.context_today(self)
                for lead in pipeline:
                    created = lead.create_date.date() if lead.create_date else None
                    ws.write(row, 0, lead.name or '', f['bold'])
                    ws.write(row, 1, lead.partner_id.name or '', f['text'])
                    ws.write(row, 2, lead.sales_employee_id.name or '' if 'sales_employee_id' in lead._fields
                             else '', f['text'])
                    ws.write(row, 3, lead.stage_id.name or '', f['text'])
                    ws.write(row, 4, dashboard._paseo_lead_amount(lead), f['money'])
                    ws.write(row, 5, (lead.probability or 0.0) / 100.0, f['pct'])
                    if created:
                        ws.write_datetime(row, 6, created, f['date'])
                        ws.write(row, 7, max((today - created).days, 0), f['int'])
                    else:
                        ws.write(row, 6, '', f['text'])
                        ws.write(row, 7, '', f['text'])
                    row += 1
                last = row - 1
                ws.write(row, 0, _('Total'), f['tot_text'])
                for col in (1, 2, 3, 5, 6, 7):
                    ws.write(row, col, '', f['tot_text'])
                ws.write_formula(row, 4, '=SUM(E%d:E%d)' % (first + 1, last + 1), f['tot_money'],
                                 sum(dashboard._paseo_lead_amount(lead) for lead in pipeline))
                data_bar(ws, first, last, 5, '#0D6EFD')
                ws.autofilter(head_row, 0, last, len(headers) - 1)
                ws.freeze_panes(head_row + 1, 1)

        for sheet in book.worksheets():
            sheet.set_landscape()
            sheet.fit_to_pages(1, 0)
            sheet.set_paper(9)  # A4
        book.close()
        return buffer.getvalue()


class ReportPaseoCrm(models.AbstractModel):
    _name = 'report.paseo_ms_target.report_crm_document'
    _description = 'Paseo CRM Report (PDF)'

    @api.model
    def _get_report_values(self, docids, data=None):
        docs = self.env['paseo.crm.report.wizard'].browse(docids)
        return {
            'doc_ids': docids,
            'doc_model': 'paseo.crm.report.wizard',
            'docs': docs,
            'reports': {doc.id: doc._paseo_pdf_values() for doc in docs},
        }

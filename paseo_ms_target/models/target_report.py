import base64
import io
import re

from odoo import Command, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import format_amount
from odoo.tools.misc import format_date, format_datetime

from .target_dashboard import COMPARE_TO, PERIOD_TYPES, STATUS_FILTERS, company_lines

import xlsxwriter
from xlsxwriter.utility import xl_col_to_name

# Excel palette (same colours as the dashboard)
XL_ORANGE = '#E67E22'
XL_ORANGE_SOFT = '#FFF1DF'
XL_BORDER = '#F2D6B5'
XL_TEXT = '#44403C'
XL_STATUS = {
    'achieved': ('#DCFCE7', '#15803D'),
    'on_track': ('#DBEAFE', '#1D4ED8'),
    'behind': ('#FFEDD5', '#C2410C'),
    'at_risk': ('#FEE2E2', '#DC2626'),
    'missed': ('#FEE2E2', '#DC2626'),
    'upcoming': ('#F1F5F9', '#475569'),
    'no_target': ('#F1F5F9', '#475569'),
}
TONE_COLORS = {'success': '#22A06B', 'info': '#0D6EFD', 'warning': '#F58A2E', 'danger': '#E5484D',
               'secondary': '#7B838B', 'muted': '#C9CED4'}


class PaseoTargetReportWizard(models.TransientModel):
    _name = 'paseo.target.report.wizard'
    _description = 'Paseo Target Report'

    # ------------------------------------------------------------------
    # Filters (same meaning as on the Target Dashboard)
    # ------------------------------------------------------------------
    period_type = fields.Selection(PERIOD_TYPES, string='View', default='month', required=True)
    year = fields.Selection('_selection_years', string='Financial Year', required=True)
    month = fields.Selection('_selection_months', string='Month', required=True)
    quarter = fields.Selection('_selection_quarters', string='Quarter', required=True)
    basis = fields.Selection(
        [('order', 'Orders'), ('invoice', 'Invoices')],
        string='Achievement From', default='order', required=True)
    employee_id = fields.Many2one(
        'hr.employee', string='Sales Person', domain="[('is_crm_salesperson', '=', True)]",
        help='Leave empty for every sales person with a target.')
    team_id = fields.Many2one('crm.team', string='Sales Team')
    include_draft = fields.Boolean(string='Include Draft Targets')
    company_ids = fields.Many2many(
        'res.company', 'paseo_target_report_wizard_company_rel', 'wizard_id', 'company_id',
        string='Companies', default=lambda self: self.env.companies,
        help='Leave empty to use all companies you are allowed to see.')
    compare_to = fields.Selection(COMPARE_TO, string='Compare With', default='previous', required=True)
    display_currency_id = fields.Many2one(
        'res.currency', string='Show Amounts In', domain="[('active', '=', True)]",
        help='Leave empty to follow the selected companies. Company-wise Attainment always uses '
             'the currency of each target.')
    status_filter = fields.Selection(STATUS_FILTERS, string='Sales Persons', default='all', required=True)

    # ------------------------------------------------------------------
    # Sections
    # ------------------------------------------------------------------
    include_summary = fields.Boolean('Summary', default=True)
    include_leaderboard = fields.Boolean('Leaderboard', default=True)
    include_companies = fields.Boolean('Company-wise Attainment', default=True)
    include_trend = fields.Boolean('Monthly Trend', default=True)
    include_teams = fields.Boolean('Team Summary', default=True)
    include_lines = fields.Boolean('Target Periods (detail)', default=True)

    range_label = fields.Char(compute='_compute_range')
    range_dates = fields.Char(compute='_compute_range')

    xlsx_file = fields.Binary('Excel File', readonly=True, attachment=True)
    xlsx_filename = fields.Char(readonly=True)

    # ------------------------------------------------------------------
    # Selections / defaults (delegated to the dashboard: fiscal year aware)
    # ------------------------------------------------------------------
    @api.model
    def _selection_years(self):
        return self.env['paseo.target.dashboard']._selection_years()

    @api.model
    def _selection_months(self):
        return self.env['paseo.target.dashboard']._selection_months()

    @api.model
    def _selection_quarters(self):
        return self.env['paseo.target.dashboard']._selection_quarters()

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        Dashboard = self.env['paseo.target.dashboard']
        period = Dashboard._paseo_period_vals(fields.Date.context_today(self))
        for key, value in period.items():
            if key in fields_list and not res.get(key):
                res[key] = value
        # opened from the menu: reuse the other filters of the user's dashboard
        if not self.env.context.get('paseo_no_dashboard_defaults'):
            dashboard = Dashboard.search([('user_id', '=', self.env.uid)], limit=1)
            if dashboard:
                for fname in ('basis', 'employee_id', 'team_id', 'include_draft', 'compare_to',
                              'display_currency_id'):
                    if fname in fields_list and 'default_%s' % fname not in self.env.context:
                        value = dashboard[fname]
                        res[fname] = value.id if isinstance(value, models.BaseModel) else value
        return res

    @api.depends('period_type', 'year', 'month', 'quarter')
    def _compute_range(self):
        Dashboard = self.env['paseo.target.dashboard']
        for wizard in self:
            d_from, d_to = Dashboard._paseo_period_range(
                wizard.period_type, wizard.year, wizard.month, wizard.quarter)
            wizard.range_label = Dashboard._paseo_period_label(
                wizard.period_type, wizard.year, d_from, d_to, wizard.quarter)
            wizard.range_dates = '%s → %s' % (
                format_date(self.env, d_from), format_date(self.env, d_to)) if d_from else ''

    # ------------------------------------------------------------------
    # Data
    # ------------------------------------------------------------------
    def _paseo_dashboard(self):
        """In-memory dashboard with the wizard filters (no record is written)."""
        self.ensure_one()
        allowed = self.env.companies
        companies = (self.company_ids & allowed) or allowed
        return self.env['paseo.target.dashboard'].new({
            'user_id': self.env.uid,
            'period_type': self.period_type,
            'year': self.year,
            'month': self.month,
            'quarter': self.quarter,
            'basis': self.basis,
            'employee_id': self.employee_id.id,
            'team_id': self.team_id.id,
            'include_draft': self.include_draft,
            'compare_to': self.compare_to,
            'status_filter': self.status_filter,
            'display_currency_id': self.display_currency_id.id,
            'company_ids': [Command.set(companies.ids)],
        })

    def _paseo_check_sections(self):
        if not any((self.include_summary, self.include_leaderboard, self.include_companies, self.include_trend,
                    self.include_teams, self.include_lines)):
            raise UserError(self.env._('Select at least one section to include in the report.'))

    def _paseo_payload(self):
        """Everything the Excel and PDF reports need, in raw values."""
        self.ensure_one()
        dashboard = self._paseo_dashboard()
        data = dashboard._paseo_compute_data()
        currency = data['currency'] if data else dashboard._paseo_display_currency()
        selection = lambda fname: dict(self._fields[fname]._description_selection(self.env))  # noqa: E731
        payload = {
            'dashboard': dashboard,
            'currency': currency,
            'company_names': ', '.join(((self.company_ids & self.env.companies) or self.env.companies).mapped('name')),
            'range_label': dashboard.range_label,
            'range_dates': dashboard.range_dates,
            'basis_label': selection('basis').get(self.basis, ''),
            'compare_label': '%s%s' % (selection('compare_to').get(self.compare_to, ''),
                                       ' (%s)' % dashboard.prev_label if dashboard.prev_label else ''),
            'status_filter_label': selection('status_filter').get(self.status_filter, ''),
            'employee_name': self.employee_id.name or self.env._('All'),
            'team_name': self.team_id.name or self.env._('All'),
            'generated_on': format_datetime(self.env, fields.Datetime.now()),
            'generated_by': self.env.user.name,
            'data': data,
            'rows': dashboard._paseo_filter_rows(data['rows']) if data else [],
            'lines': self.env['sale.employee.target.line'],
            'comparison_text': dashboard._paseo_comparison_text(data) if data and data['rows'] else '',
        }
        if self.include_lines and data:
            lines = dashboard._paseo_range_lines()
            lines.sudo()._refresh_achievement()
            payload['lines'] = lines.sudo().sorted(lambda l: (l.employee_id.name or '', l.date_from))
        return payload

    def _paseo_filename(self, extension):
        label = re.sub(r'[^\w\-]+', '_', self.range_label or 'report').strip('_')
        return 'Target_Report_%s.%s' % (label, extension)

    def _paseo_status_label(self, status):
        return self.env['paseo.target.dashboard']._paseo_status_label(status)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def action_download_xlsx(self):
        self.ensure_one()
        self._paseo_check_sections()
        content = self._paseo_build_xlsx(self._paseo_payload())
        filename = self._paseo_filename('xlsx')
        self.write({'xlsx_file': base64.b64encode(content).decode(), 'xlsx_filename': filename})
        return {
            'type': 'ir.actions.act_url',
            'url': '/web/content/?model=%s&id=%s&field=xlsx_file&filename_field=xlsx_filename&download=true'
                   % (self._name, self.id),
            'target': 'self',
        }

    def action_download_pdf(self):
        self.ensure_one()
        self._paseo_check_sections()
        return self.env.ref('paseo_ms_target.action_report_paseo_target').report_action(self)

    # ------------------------------------------------------------------
    # PDF values (pre-formatted strings for the QWeb template)
    # ------------------------------------------------------------------
    def _paseo_pdf_values(self):
        self.ensure_one()
        payload = self._paseo_payload()
        data, currency = payload['data'], payload['currency']
        dashboard = payload['dashboard']
        money = lambda amount, cur=currency: format_amount(self.env, amount, cur)  # noqa: E731
        pct = lambda rate: '%.1f%%' % (rate * 100.0)  # noqa: E731
        bar = lambda rate: min(max(rate * 100.0, 0.0), 100.0)  # noqa: E731
        tone = lambda rate: TONE_COLORS[dashboard._paseo_tone(rate)]  # noqa: E731

        def change_text(change):
            if change is None:
                return '—'
            return '%s %.0f%%' % ('↑' if change >= 0 else '↓', abs(change * 100.0))

        values = dict(payload, has_data=bool(data and data['rows']))
        if not values['has_data']:
            return values

        totals, pace = data['totals'], data['pace']
        is_running = pace['is_running']
        status_colors = XL_STATUS[totals['status']]
        values['summary'] = {
            'target': money(totals['target']),
            'achieved': money(totals['achieved']),
            'balance': money(abs(totals['balance'])),
            'balance_label': self.env._('Exceeded By') if totals['balance'] < 0 else self.env._('Remaining'),
            'rate': pct(totals['rate']),
            'rate_bar': bar(totals['rate']),
            'rate_color': tone(totals['rate']) if totals['target'] else TONE_COLORS['secondary'],
            'status': self._paseo_status_label(totals['status']),
            'status_bg': status_colors[0],
            'status_fg': status_colors[1],
            'count': totals['count'],
            'reached': totals['reached'],
            'on_track': totals['on_track'],
            'behind': totals['behind'],
            'prev_achieved': money(totals['prev_achieved']),
            'prev_label': data['prev'][2],
            'comparison': payload['comparison_text'],
            'is_running': is_running,
            'days': '%s / %s' % (pace['days_elapsed'], pace['days_total']),
            'expected': money(pace['expected']),
            'pace': '%.0f%%' % (pace['pace_rate'] * 100.0),
            'required_per_day': money(pace['required_per_day']),
            'days_left': pace['days_left'],
        }

        rows = []
        for r in payload['rows']:
            colors = XL_STATUS[r['status']]
            rows.append({
                'rank': r['rank'],
                'name': r['name'],
                'teams': r['teams'],
                'target': money(r['target']),
                'achieved': money(r['achieved']),
                'balance': ('+' if r['balance'] < 0 else '') + money(abs(r['balance'])),
                'balance_neg': r['balance'] > 0,
                'rate': pct(r['rate']),
                'bar': bar(r['rate']),
                'color': tone(r['rate']),
                'change': change_text(r['change']),
                'change_up': r['change'] is not None and r['change'] >= 0,
                'status': self._paseo_status_label(r['status']),
                'status_bg': colors[0],
                'status_fg': colors[1],
            })
        shown_target = sum(r['target'] for r in payload['rows'])
        shown_achieved = sum(r['achieved'] for r in payload['rows'])
        shown_rate = shown_achieved / shown_target if shown_target else 0.0
        values['leaderboard'] = rows
        values['leaderboard_total'] = {
            'label': self.env._('Total (%s shown)', len(rows)) if len(rows) != len(data['rows']) else self.env._('Total'),
            'target': money(shown_target),
            'achieved': money(shown_achieved),
            'balance': money(shown_target - shown_achieved),
            'rate': pct(shown_rate),
            'bar': bar(shown_rate),
            'color': tone(shown_rate),
        }

        split_lines, split_totals = company_lines(data, payload['rows'])
        values['split_rows'] = [{
            'company': line['company'],
            'name': line['name'],
            'target_for': line['target_for'],
            'currency': line['currency'].name,
            'target': money(line['target'], line['currency']),
            'achieved': money(line['achieved'], line['currency']),
            'rate': pct(line['rate']),
            'bar': bar(line['rate']),
            'color': tone(line['rate']),
        } for line in split_lines]
        values['split_totals'] = [{
            'label': self.env._('Total') if len(split_totals) == 1 else self.env._('Total %s', t['currency'].name),
            'currency': t['currency'].name,
            'target': money(t['target'], t['currency']),
            'achieved': money(t['achieved'], t['currency']),
            'rate': pct(t['rate']),
        } for t in split_totals]
        values['currency_note'] = dashboard._paseo_currency_note(data) or ''

        trend = []
        today = data['today']
        top = max(max(data['trend_target'] or [0.0]), max(data['trend_achieved'] or [0.0]), 1.0)
        for (m_from, m_to), tgt, ach in zip(data['months'], data['trend_target'], data['trend_achieved']):
            rate = ach / tgt if tgt else 0.0
            trend.append({
                'month': format_date(self.env, m_from, date_format='MMM y'),
                'target': money(tgt),
                'achieved': money(ach),
                'rate': pct(rate) if tgt and m_from <= today else '—',
                'target_bar': tgt / top * 100.0,
                'achieved_bar': max(ach, 0.0) / top * 100.0,
                'color': tone(rate) if tgt and m_from <= today else TONE_COLORS['muted'],
                'selected': m_from <= data['date_to'] and m_to >= data['date_from'],
            })
        values['trend'] = trend
        values['trend_total'] = {'target': money(sum(data['trend_target'])),
                                 'achieved': money(sum(data['trend_achieved']))}

        teams = []
        for name, team in sorted(data['teams'].items(),
                                 key=lambda kv: -(kv[1]['achieved'] / kv[1]['target'] if kv[1]['target'] else 0)):
            rate = team['achieved'] / team['target'] if team['target'] else 0.0
            teams.append({'name': name or self.env._('No Team'), 'count': len(team['employees']),
                          'target': money(team['target']), 'achieved': money(team['achieved']),
                          'rate': pct(rate), 'bar': bar(rate), 'color': tone(rate)})
        values['teams'] = teams

        state_labels = dict(payload['lines']._fields['state']._description_selection(self.env)) \
            if payload['lines'] else {}
        values['period_lines'] = [{
            'employee': line.employee_id.name,
            'team': line.team_id.name or '',
            'company': line.company_id.name,
            'period': line.name,
            'dates': '%s → %s' % (format_date(self.env, line.date_from), format_date(self.env, line.date_to)),
            'target': money(line.target_amount, line.currency_id),
            'achieved': money(line.achieved_amount, line.currency_id),
            'balance': ('+' if line.balance_amount < 0 else '') + money(abs(line.balance_amount), line.currency_id),
            'balance_neg': line.balance_amount > 0,
            'rate': '%.1f%%' % line.achievement_rate,
            'state': state_labels.get(line.state, line.state or ''),
        } for line in payload['lines']]
        return values

    # ------------------------------------------------------------------
    # Excel
    # ------------------------------------------------------------------
    @staticmethod
    def _paseo_xlsx_money_format(currency):
        decimals = currency.decimal_places or 0
        number = '#,##0' + ('.' + '0' * decimals if decimals else '')
        symbol = (currency.symbol or currency.name or '').replace('"', '')
        if currency.position == 'after':
            fmt = '%s" %s"' % (number, symbol)
        else:
            fmt = '"%s"%s' % (symbol, number)
        return '%s;[Red]-%s' % (fmt, fmt)

    def _paseo_build_xlsx(self, payload):
        self.ensure_one()
        _ = self.env._
        data, currency = payload['data'], payload['currency']
        buffer = io.BytesIO()
        book = xlsxwriter.Workbook(buffer, {'in_memory': True, 'default_date_format': 'dd/mm/yyyy'})
        money_fmt = self._paseo_xlsx_money_format(currency)

        base = {'font_name': 'Calibri', 'font_size': 10, 'font_color': XL_TEXT, 'valign': 'vcenter'}
        fmt = lambda **kw: book.add_format(dict(base, **kw))  # noqa: E731
        f = {
            'title': fmt(bold=True, font_size=16, font_color='#78350F'),
            'subtitle': fmt(font_size=10, font_color='#9A5B1A'),
            'label': fmt(bold=True, font_color='#9A5B1A'),
            'value': fmt(),
            'head': fmt(bold=True, font_color='#92400E', bg_color=XL_ORANGE_SOFT, border=1,
                        border_color=XL_BORDER, text_wrap=True),
            'head_r': fmt(bold=True, font_color='#92400E', bg_color=XL_ORANGE_SOFT, border=1,
                          border_color=XL_BORDER, align='right', text_wrap=True),
            'text': fmt(border=1, border_color='#F5EADC'),
            'bold': fmt(border=1, border_color='#F5EADC', bold=True),
            'int': fmt(border=1, border_color='#F5EADC', num_format='0', align='center'),
            'money': fmt(border=1, border_color='#F5EADC', num_format=money_fmt),
            'pct': fmt(border=1, border_color='#F5EADC', num_format='0.0%'),
            'change_up': fmt(border=1, border_color='#F5EADC', num_format='"↑ "0%;"↓ "0%', font_color='#15803D',
                             bold=True),
            'change_down': fmt(border=1, border_color='#F5EADC', num_format='"↑ "0%;"↓ "0%', font_color='#DC2626',
                               bold=True),
            'dash': fmt(border=1, border_color='#F5EADC', align='center', font_color='#9296A5'),
            'date': fmt(border=1, border_color='#F5EADC', num_format='dd/mm/yyyy', align='center'),
            'tot_text': fmt(bold=True, bg_color=XL_ORANGE_SOFT, border=1, border_color=XL_BORDER, font_color='#78350F'),
            'tot_money': fmt(bold=True, bg_color=XL_ORANGE_SOFT, border=1, border_color=XL_BORDER,
                             font_color='#78350F', num_format=money_fmt),
            'tot_pct': fmt(bold=True, bg_color=XL_ORANGE_SOFT, border=1, border_color=XL_BORDER,
                           font_color='#78350F', num_format='0.0%'),
            'tot_int': fmt(bold=True, bg_color=XL_ORANGE_SOFT, border=1, border_color=XL_BORDER,
                           font_color='#78350F', num_format='0', align='center'),
            'kpi_label': fmt(bold=True, font_color='#FFFFFF', bg_color=XL_ORANGE, border=1, border_color=XL_ORANGE),
            'kpi_money': fmt(bold=True, font_size=12, border=1, border_color=XL_BORDER, num_format=money_fmt),
            'kpi_pct': fmt(bold=True, font_size=12, border=1, border_color=XL_BORDER, num_format='0.0%'),
            'kpi_int': fmt(bold=True, font_size=12, border=1, border_color=XL_BORDER, num_format='0', align='left'),
            'kpi_text': fmt(bold=True, font_size=12, border=1, border_color=XL_BORDER),
            'note': fmt(italic=True, font_color='#78716C', text_wrap=True, valign='top'),
            'empty': fmt(italic=True, font_color='#9296A5'),
        }
        status_fmt = {key: fmt(border=1, border_color='#F5EADC', bold=True, align='center', bg_color=bg, font_color=fg)
                      for key, (bg, fg) in XL_STATUS.items()}

        def header_block(sheet, title, width):
            """Title + report filters; returns the next free row."""
            sheet.merge_range(0, 0, 0, width - 1, title, f['title'])
            sheet.merge_range(1, 0, 1, width - 1, '%s   ·   %s' % (payload['range_label'], payload['range_dates']),
                              f['subtitle'])
            info = [
                (_('Based on'), payload['basis_label']),
                (_('Companies'), payload['company_names']),
                (_('Sales Person'), payload['employee_name']),
                (_('Sales Team'), payload['team_name']),
                (_('Currency'), currency.name),
                (_('Generated'), '%s · %s' % (payload['generated_on'], payload['generated_by'])),
            ]
            row = 3
            for label, value in info:
                sheet.merge_range(row, 0, row, 1, label, f['label'])
                sheet.merge_range(row, 2, row, max(width - 1, 3), value or '', f['value'])
                row += 1
            return row + 1

        def table(sheet, row, headers, widths):
            for col, (label, width) in enumerate(zip(headers, widths)):
                sheet.write(row, col, label, f['head'])
                sheet.set_column(col, col, width)
            sheet.set_row(row, 30)
            return row + 1

        def no_data(sheet, row):
            sheet.write(row, 0, _('No sales person has a target in this period with these filters.'), f['empty'])

        has_data = bool(data and data['rows'])
        rows = payload['rows']

        # ---------------- Summary ----------------
        if self.include_summary:
            ws = book.add_worksheet(_('Summary'))
            ws.hide_gridlines(2)
            ws.set_column(0, 0, 28)
            ws.set_column(1, 3, 22)
            row = header_block(ws, _('Target Report'), 4)
            if not has_data:
                no_data(ws, row)
            else:
                totals, pace = data['totals'], data['pace']
                kpis = [
                    (_('Target'), totals['target'], 'kpi_money'),
                    (_('Achieved'), totals['achieved'], 'kpi_money'),
                    (_('Exceeded By') if totals['balance'] < 0 else _('Remaining'), abs(totals['balance']), 'kpi_money'),
                    (_('Achievement'), totals['rate'], 'kpi_pct'),
                    (_('Status'), self._paseo_status_label(totals['status']), 'kpi_text'),
                    (_('Sales Persons'), totals['count'], 'kpi_int'),
                    (_('Reached Target'), totals['reached'], 'kpi_int'),
                    (_('On Track'), totals['on_track'], 'kpi_int'),
                    (_('Behind / Missed'), totals['behind'], 'kpi_int'),
                ]
                if data['prev'][0]:
                    kpis += [
                        (_('Achieved in %s', data['prev'][2]), totals['prev_achieved'], 'kpi_money'),
                        (_('Change vs %s', data['prev'][2]), payload['comparison_text'], 'kpi_text'),
                    ]
                if pace['is_running']:
                    kpis += [
                        (_('Days elapsed'), '%s / %s' % (pace['days_elapsed'], pace['days_total']), 'kpi_text'),
                        (_('Expected by today'), pace['expected'], 'kpi_money'),
                        (_('Pace (achieved vs expected)'), pace['pace_rate'], 'kpi_pct'),
                        (_('Required per day'), pace['required_per_day'], 'kpi_money'),
                    ]
                ws.write(row, 0, _('Key figure'), f['head'])
                ws.write(row, 1, _('Value'), f['head'])
                row += 1
                for label, value, style in kpis:
                    ws.write(row, 0, label, f['bold'])
                    ws.write(row, 1, value, f[style])
                    row += 1
                ws.merge_range(row + 1, 0, row + 3, 3, _(
                    'Quarterly or yearly targets are spread evenly per day when a shorter period is viewed. '
                    'Achievement is the untaxed amount of confirmed sales orders or posted invoices (minus credit '
                    'notes), in the currency of the current company.'), f['note'])

        # ---------------- Leaderboard ----------------
        if self.include_leaderboard:
            ws = book.add_worksheet(_('Leaderboard'))
            headers = [_('Rank'), _('Sales Person'), _('Sales Team'), _('Target'), _('Achieved'), _('Balance'),
                       _('Achievement'), (_('Achieved %s', data['prev'][2]) if data and data['prev'][0] else _('No comparison')), _('Change')]
            widths = [7, 28, 20, 16, 16, 16, 13, 18, 10]
            headers.append(_('Status'))
            widths.append(13)
            row = header_block(ws, _('Sales Person Leaderboard'), len(headers))
            if self.status_filter != 'all':
                ws.write(row - 1, 0, _('Showing: %s', payload['status_filter_label']), f['label'])
            if not rows:
                no_data(ws, row)
            else:
                head_row = row
                row = table(ws, row, headers, widths)
                first = row
                for r in rows:
                    col_vals = [
                        (r['rank'], 'int'), (r['name'], 'bold'), (r['teams'] or '', 'text'),
                        (r['target'], 'money'), (r['achieved'], 'money'), (None, 'balance'),
                        (None, 'rate'), (r['prev_achieved'], 'money'),
                        (r['change'] if r['change'] is not None else '—',
                         'dash' if r['change'] is None else 'change_up' if r['change'] >= 0 else 'change_down'),
                    ]
                    for col, (value, style) in enumerate(col_vals):
                        if style == 'balance':
                            ws.write_formula(row, col, '=D%d-E%d' % (row + 1, row + 1), f['money'], r['balance'])
                        elif style == 'rate':
                            ws.write_formula(row, col, '=IF(D%d=0,0,E%d/D%d)' % (row + 1, row + 1, row + 1),
                                             f['pct'], r['rate'])
                        else:
                            ws.write(row, col, value, f[style])
                    ws.write(row, len(col_vals), self._paseo_status_label(r['status']), status_fmt[r['status']])
                    row += 1
                last = row - 1
                sums = {
                    3: sum(r['target'] for r in rows),
                    4: sum(r['achieved'] for r in rows),
                    5: sum(r['balance'] for r in rows),
                    7: sum(r['prev_achieved'] for r in rows),
                }
                ratio = lambda num, den: num / den if den else 0.0  # noqa: E731
                ws.write(row, 0, '', f['tot_text'])
                ws.write(row, 1, _('Total'), f['tot_text'])
                ws.write(row, 2, '', f['tot_text'])
                for col in (3, 4, 5, 7):
                    letter = chr(ord('A') + col)
                    ws.write_formula(row, col, '=SUM(%s%d:%s%d)' % (letter, first + 1, letter, last + 1),
                                     f['tot_money'], sums[col])
                ws.write_formula(row, 6, '=IF(D%d=0,0,E%d/D%d)' % (row + 1, row + 1, row + 1), f['tot_pct'],
                                 ratio(sums[4], sums[3]))
                ws.write_formula(row, 8, '=IF(H%d=0,"—",(E%d-H%d)/ABS(H%d))' % (row + 1, row + 1, row + 1, row + 1),
                                 f['tot_pct'], ratio(sums[4] - sums[7], abs(sums[7])) if sums[7] else '—')
                extra = 9
                ws.write(row, extra, '', f['tot_text'])
                ws.conditional_format(first, 6, last, 6, {
                    'type': 'data_bar', 'bar_color': '#34C38F', 'bar_solid': True,
                    'min_type': 'num', 'min_value': 0, 'max_type': 'num', 'max_value': 1})
                ws.autofilter(head_row, 0, last, len(headers) - 1)
                ws.freeze_panes(head_row + 1, 2)

        # ---------------- Achievement by company ----------------
        split_lines, split_totals = company_lines(data, rows) if data else ([], [])
        if self.include_companies and split_lines:
            ws = book.add_worksheet(_('By Company'))
            headers = [_('Company'), _('Sales Person'), _('Currency'), _('Target'), _('Achieved'), _('% of Target')]
            row = header_block(ws, _('Company-wise Attainment'), len(headers))
            ws.write(row - 1, 0, _('One line per company and sales person, in the currency set on the target: '
                                   'achieved is what he sold in that company.'), f['label'])
            head_row = row
            row = table(ws, row, headers, [26, 26, 10, 18, 18, 13])
            cur_formats = {}

            def cur_fmt(cur, total=False):
                key = (cur.id, total)
                if key not in cur_formats:
                    style = {'num_format': self._paseo_xlsx_money_format(cur), 'border': 1}
                    if total:
                        style.update(bold=True, bg_color=XL_ORANGE_SOFT, border_color=XL_BORDER,
                                     font_color='#78350F')
                    else:
                        style.update(border_color='#F5EADC')
                    cur_formats[key] = fmt(**style)
                return cur_formats[key]

            first = row
            for line in split_lines:
                n = row + 1
                ws.write(row, 0, line['company'], f['bold'])
                ws.write(row, 1, line['name'], f['text'])
                ws.write(row, 2, line['currency'].name, f['text'])
                ws.write(row, 3, line['target'], cur_fmt(line['currency']))
                ws.write(row, 4, line['achieved'], cur_fmt(line['currency']))
                ws.write_formula(row, 5, '=IF(D%d=0,0,E%d/D%d)' % (n, n, n), f['pct'], line['rate'])
                row += 1
            last = row - 1
            ws.conditional_format(first, 5, last, 5, {
                'type': 'data_bar', 'bar_color': '#34C38F', 'bar_solid': True,
                'min_type': 'num', 'min_value': 0, 'max_type': 'num', 'max_value': 1})
            ws.autofilter(head_row, 0, last, len(headers) - 1)
            # one total per currency; a shared target is counted once
            for total in split_totals:
                n = row + 1
                cur = total['currency']
                ws.write(row, 0, _('Total') if len(split_totals) == 1 else _('Total %s', cur.name), f['tot_text'])
                ws.write(row, 1, '', f['tot_text'])
                ws.write(row, 2, cur.name, f['tot_text'])
                ws.write(row, 3, total['target'], cur_fmt(cur, True))
                ws.write_formula(row, 4, '=SUMIF(C%d:C%d,"%s",E%d:E%d)' % (first + 1, last + 1, cur.name,
                                                                        first + 1, last + 1),
                                 cur_fmt(cur, True), total['achieved'])
                ws.write_formula(row, 5, '=IF(D%d=0,0,E%d/D%d)' % (n, n, n), f['tot_pct'], total['rate'])
                row += 1
            ws.freeze_panes(head_row + 1, 2)

        # ---------------- Monthly trend ----------------
        if self.include_trend:
            ws = book.add_worksheet(_('Monthly Trend'))
            headers = [_('Month'), _('Target'), _('Achieved'), _('Achievement'), _('Selected Period')]
            row = header_block(ws, _('Monthly Trend (whole year)'), len(headers))
            if not has_data:
                no_data(ws, row)
            else:
                row = table(ws, row, headers, [16, 18, 18, 14, 16])
                first = row
                today = data['today']
                for (m_from, m_to), tgt, ach in zip(data['months'], data['trend_target'], data['trend_achieved']):
                    selected = m_from <= data['date_to'] and m_to >= data['date_from']
                    ws.write(row, 0, format_date(self.env, m_from, date_format='MMM y'),
                             f['bold'] if selected else f['text'])
                    ws.write(row, 1, tgt, f['money'])
                    ws.write(row, 2, ach, f['money'])
                    if tgt and m_from <= today:
                        ws.write_formula(row, 3, '=IF(B%d=0,0,C%d/B%d)' % (row + 1, row + 1, row + 1),
                                         f['pct'], ach / tgt)
                    else:
                        ws.write(row, 3, '—', f['dash'])
                    ws.write(row, 4, _('Yes') if selected else '', f['text'])
                    row += 1
                last = row - 1
                year_target, year_achieved = sum(data['trend_target']), sum(data['trend_achieved'])
                ws.write(row, 0, _('Year total'), f['tot_text'])
                ws.write_formula(row, 1, '=SUM(B%d:B%d)' % (first + 1, last + 1), f['tot_money'], year_target)
                ws.write_formula(row, 2, '=SUM(C%d:C%d)' % (first + 1, last + 1), f['tot_money'], year_achieved)
                ws.write_formula(row, 3, '=IF(B%d=0,0,C%d/B%d)' % (row + 1, row + 1, row + 1), f['tot_pct'],
                                 year_achieved / year_target if year_target else 0.0)
                ws.write(row, 4, '', f['tot_text'])

                sheet_name = ws.get_name().replace("'", "''")
                chart = book.add_chart({'type': 'column'})
                chart.add_series({
                    'name': _('Target'),
                    'categories': "='%s'!$A$%d:$A$%d" % (sheet_name, first + 1, last + 1),
                    'values': "='%s'!$B$%d:$B$%d" % (sheet_name, first + 1, last + 1),
                    'fill': {'color': '#E7DCCD'}, 'border': {'color': '#C9A77D', 'dash_type': 'dash'},
                })
                chart.add_series({
                    'name': _('Achieved'),
                    'categories': "='%s'!$A$%d:$A$%d" % (sheet_name, first + 1, last + 1),
                    'values': "='%s'!$C$%d:$C$%d" % (sheet_name, first + 1, last + 1),
                    'fill': {'color': '#22A06B'},
                })
                chart.set_title({'name': _('Target vs Achieved'), 'name_font': {'size': 12, 'color': '#78350F'}})
                chart.set_y_axis({'min': 0, 'num_format': money_fmt.split(';')[0], 'major_gridlines': {
                    'visible': True, 'line': {'color': '#EEE3D6'}}})
                chart.set_legend({'position': 'bottom'})
                chart.set_size({'width': 760, 'height': 340})
                ws.insert_chart(row + 2, 0, chart)

        # ---------------- Teams ----------------
        if self.include_teams:
            ws = book.add_worksheet(_('Teams'))
            headers = [_('Sales Team'), _('Sales Persons'), _('Target'), _('Achieved'), _('Achievement')]
            row = header_block(ws, _('Team Summary'), len(headers))
            team_items = sorted((data or {}).get('teams', {}).items(),
                                key=lambda kv: -(kv[1]['achieved'] / kv[1]['target'] if kv[1]['target'] else 0))
            if not team_items:
                no_data(ws, row)
            else:
                row = table(ws, row, headers, [26, 14, 18, 18, 14])
                first = row
                for name, team in team_items:
                    ws.write(row, 0, name or _('No Team'), f['bold'])
                    ws.write(row, 1, len(team['employees']), f['int'])
                    ws.write(row, 2, team['target'], f['money'])
                    ws.write(row, 3, team['achieved'], f['money'])
                    ws.write_formula(row, 4, '=IF(C%d=0,0,D%d/C%d)' % (row + 1, row + 1, row + 1), f['pct'],
                                     team['achieved'] / team['target'] if team['target'] else 0.0)
                    row += 1
                last = row - 1
                team_count = sum(len(team['employees']) for _name, team in team_items)
                team_target = sum(team['target'] for _name, team in team_items)
                team_achieved = sum(team['achieved'] for _name, team in team_items)
                ws.write(row, 0, _('Total'), f['tot_text'])
                ws.write_formula(row, 1, '=SUM(B%d:B%d)' % (first + 1, last + 1), f['tot_int'], team_count)
                ws.write_formula(row, 2, '=SUM(C%d:C%d)' % (first + 1, last + 1), f['tot_money'], team_target)
                ws.write_formula(row, 3, '=SUM(D%d:D%d)' % (first + 1, last + 1), f['tot_money'], team_achieved)
                ws.write_formula(row, 4, '=IF(C%d=0,0,D%d/C%d)' % (row + 1, row + 1, row + 1), f['tot_pct'],
                                 team_achieved / team_target if team_target else 0.0)
                ws.conditional_format(first, 4, last, 4, {
                    'type': 'data_bar', 'bar_color': '#34C38F', 'bar_solid': True,
                    'min_type': 'num', 'min_value': 0, 'max_type': 'num', 'max_value': 1})

        # ---------------- Target periods ----------------
        if self.include_lines:
            ws = book.add_worksheet(_('Target Periods'))
            headers = [_('Sales Person'), _('Sales Team'), _('Company'), _('Period'), _('From'), _('To'),
                       _('Currency'), _('Target'), _('Achieved'), _('Balance'), _('Achievement'), _('State')]
            row = header_block(ws, _('Target Periods'), len(headers))
            lines = payload['lines']
            if not lines:
                no_data(ws, row)
            else:
                state_labels = dict(lines._fields['state']._description_selection(self.env))
                head_row = row
                row = table(ws, row, headers, [26, 18, 20, 18, 12, 12, 10, 16, 16, 16, 13, 11])
                first = row
                line_formats = {}
                for line in lines:
                    cur = line.currency_id or currency
                    if cur not in line_formats:
                        line_formats[cur] = fmt(border=1, border_color='#F5EADC',
                                                num_format=self._paseo_xlsx_money_format(cur))
                    m_fmt = line_formats[cur]
                    ws.write(row, 0, line.employee_id.name or '', f['bold'])
                    ws.write(row, 1, line.team_id.name or '', f['text'])
                    ws.write(row, 2, line.company_id.name or '', f['text'])
                    ws.write(row, 3, line.name or '', f['text'])
                    ws.write_datetime(row, 4, line.date_from, f['date'])
                    ws.write_datetime(row, 5, line.date_to, f['date'])
                    ws.write(row, 6, cur.name, f['text'])
                    ws.write(row, 7, line.target_amount, m_fmt)
                    ws.write(row, 8, line.achieved_amount, m_fmt)
                    ws.write_formula(row, 9, '=H%d-I%d' % (row + 1, row + 1), m_fmt, line.balance_amount)
                    ws.write_formula(row, 10, '=IF(H%d=0,0,I%d/H%d)' % (row + 1, row + 1, row + 1), f['pct'],
                                     line.achievement_rate / 100.0)
                    ws.write(row, 11, state_labels.get(line.state, line.state or ''), f['text'])
                    row += 1
                last = row - 1
                ws.conditional_format(first, 10, last, 10, {
                    'type': 'data_bar', 'bar_color': '#34C38F', 'bar_solid': True,
                    'min_type': 'num', 'min_value': 0, 'max_type': 'num', 'max_value': 1})
                ws.autofilter(head_row, 0, last, len(headers) - 1)
                ws.freeze_panes(head_row + 1, 1)

        for sheet in book.worksheets():
            sheet.set_landscape()
            sheet.fit_to_pages(1, 0)
            sheet.set_paper(9)  # A4
        book.close()
        return buffer.getvalue()


class ReportPaseoTarget(models.AbstractModel):
    _name = 'report.paseo_ms_target.report_target_document'
    _description = 'Paseo Target Report (PDF)'

    @api.model
    def _get_report_values(self, docids, data=None):
        docs = self.env['paseo.target.report.wizard'].browse(docids)
        return {
            'doc_ids': docids,
            'doc_model': 'paseo.target.report.wizard',
            'docs': docs,
            'reports': {doc.id: doc._paseo_pdf_values() for doc in docs},
        }

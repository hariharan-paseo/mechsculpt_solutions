# -*- coding: utf-8 -*-
"""
Month-wise attendance and overtime reports, in PDF and Excel.
Used by the Odoo wizard (Attendances > Reporting > Download Reports) and by the mobile API.
"""
import io
from datetime import datetime, timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

REPORT_KINDS = [('attendance', 'Attendance'), ('overtime', 'Overtime')]
REPORT_FORMATS = [('pdf', 'PDF'), ('xlsx', 'Excel')]
MIMETYPES = {
    'pdf': 'application/pdf',
    'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
}
MAX_DAYS = 366
REPORT_LAYOUTS = [('day', 'Day wise'), ('month', 'Month wise')]
STATE_LABELS = {'draft': 'Not submitted', 'submitted': 'Pending', 'approved': 'Approved',
                'refused': 'Rejected'}

# (key, header, type, column width); type "hours" is shown as h:mm
COLUMNS = {
    'attendance': {
        'detail': [('date', 'Date', 'text', 12), ('weekday', 'Day', 'text', 10), ('employee', 'Employee', 'text', 24),
                   ('status', 'Status', 'text', 18), ('check_in', 'Check In', 'text', 9),
                   ('check_out', 'Check Out', 'text', 9), ('worked', 'Worked Hours', 'hours', 13),
                   ('expected', 'Expected Hours', 'hours', 14), ('late', 'Late (min)', 'number', 10)],
        'summary': [('employee', 'Employee', 'text', 24), ('present', 'Present Days', 'number', 12),
                    ('absent', 'Absent Days', 'number', 12), ('leave', 'Leave Days', 'number', 11),
                    ('holidays', 'Public Holidays', 'number', 15), ('weekoffs', 'Week Offs', 'number', 10),
                    ('late_days', 'Late Days', 'number', 10), ('worked', 'Worked Hours', 'hours', 13),
                    ('expected', 'Expected Hours', 'hours', 14)],
    },
    'overtime': {
        'day': [('date', 'Date', 'text', 12), ('weekday', 'Day', 'text', 10), ('employee', 'Employee', 'text', 24),
                ('count', 'Requests', 'number', 10), ('start', 'First Start', 'text', 11),
                ('end', 'Last End', 'text', 10), ('worked', 'Worked Hours', 'hours', 13),
                ('approved', 'Approved Hours', 'hours', 14), ('status', 'Status', 'text', 24)],
        'detail': [('employee', 'Employee', 'text', 24), ('date', 'Date', 'text', 12),
                   ('reference', 'Reference', 'text', 14), ('start', 'Start', 'text', 8), ('end', 'End', 'text', 8),
                   ('worked', 'Worked Hours', 'hours', 13), ('approved', 'Approved Hours', 'hours', 14),
                   ('job', 'Job', 'text', 20), ('reason', 'Reason', 'text', 30), ('status', 'Status', 'text', 13)],
        'summary': [('employee', 'Employee', 'text', 24), ('count', 'Requests', 'number', 10),
                    ('worked', 'Worked Hours', 'hours', 13), ('approved', 'Approved Hours', 'hours', 14),
                    ('pending', 'Pending Hours', 'hours', 14), ('rejected', 'Rejected Hours', 'hours', 14)],
    },
}


def _hm(hours):
    return '%d:%02d' % divmod(int(round((hours or 0.0) * 60)), 60)


class MechTimeReport(models.AbstractModel):
    _name = 'mech.time.report'
    _description = 'Attendance / Overtime Report Builder'

    @api.model
    def _months(self, date_from, date_to):
        """[(first_day, last_day, label)] of the period, cut at date_from / date_to."""
        result, start = [], date_from
        while start <= date_to:
            next_month = (start.replace(day=1) + timedelta(days=32)).replace(day=1)
            result.append((start, min(next_month - timedelta(days=1), date_to), start.strftime('%B %Y')))
            start = next_month
        return result

    @api.model
    def _attendance_month(self, employee, first, last):
        from ..controllers.api_attendance_calendar import _EmployeeCalendar, _summary
        calendar = _EmployeeCalendar(employee, first, last)
        # days still to come are not part of a report
        day, days = first, []
        while day <= min(last, calendar.today):
            days.append(calendar.day_data(day))
            day += timedelta(days=1)
        if not days:
            return [], None
        rows = [{
            'employee': employee.name,
            'date': fields.Date.to_date(d['date']).strftime('%d-%m-%Y'),
            'weekday': d['weekday'],
            'status': d['statusLabel'],
            'check_in': d['firstCheckIn'] or '',
            'check_out': d['lastCheckOut'] or '',
            'worked': d['workedHours'],
            'expected': d['schedule']['expectedHours'] or 0.0,
            'late': d['lateMinutes'],
        } for d in days]
        total = _summary(days)
        summary = {
            'employee': employee.name,
            'present': total['presentDays'], 'absent': total['absentDays'], 'leave': total['leaveDays'],
            'holidays': total['publicHolidays'], 'weekoffs': total['weekOffs'], 'late_days': total['lateDays'],
            'worked': sum(r['worked'] for r in rows), 'expected': sum(r['expected'] for r in rows),
        }
        return rows, summary

    @api.model
    def _overtime_month(self, employee, first, last):
        records = self.env['hr.overtime.request'].sudo().search(
            [('employee_id', '=', employee.id), ('date', '>=', first), ('date', '<=', last)],
            order='date, start_datetime, id')
        if not records:
            return [], None
        tz_record = records.with_context(tz=employee._get_tz())

        def clock(value):
            return fields.Datetime.context_timestamp(tz_record, value).strftime('%H:%M') if value else ''

        rows = [{
            'employee': employee.name,
            'date': r.date.strftime('%d-%m-%Y'),
            'reference': r.name,
            'start': clock(r.start_datetime),
            'end': clock(r.end_datetime),
            'worked': r.hours,
            'approved': r._hrms_paid_hours() if r.state == 'approved' else 0.0,
            'job': r.job_number.display_name or '',
            'reason': r.reason or '',
            'status': STATE_LABELS.get(r.state, r.state),
            'state': r.state,
        } for r in records]
        summary = {
            'employee': employee.name,
            'count': len(rows),
            'worked': sum(r['worked'] for r in rows),
            'approved': sum(r['approved'] for r in rows),
            'pending': sum(r['worked'] for r in rows if r['state'] in ('draft', 'submitted')),
            'rejected': sum(r['worked'] for r in rows if r['state'] == 'refused'),
        }
        return rows, summary

    @api.model
    def _day_rows(self, kind, rows):
        """Day-wise rows: sorted by date then employee; overtime requests are added up per employee and day."""
        def day(row):
            return datetime.strptime(row['date'], '%d-%m-%Y')
        if kind == 'overtime':
            grouped = {}
            for row in rows:
                grouped.setdefault((row['date'], row['employee']), []).append(row)
            rows = []
            for (date_text, name), group in grouped.items():
                starts = [r['start'] for r in group if r['start']]
                ends = [r['end'] for r in group if r['end']]
                states = []
                for r in group:
                    if r['status'] not in states:
                        states.append(r['status'])
                rows.append({
                    'date': date_text, 'weekday': datetime.strptime(date_text, '%d-%m-%Y').strftime('%A'),
                    'employee': name, 'count': len(group),
                    'start': min(starts) if starts else '', 'end': max(ends) if ends else '',
                    'worked': sum(r['worked'] for r in group), 'approved': sum(r['approved'] for r in group),
                    'status': ', '.join(states)})
        return sorted(rows, key=lambda r: (day(r), r['employee']))

    @api.model
    def _data(self, kind, employees, date_from, date_to, layout='day'):
        if kind not in dict(REPORT_KINDS):
            raise UserError(_("Unknown report."))
        if not date_from or not date_to or date_from > date_to:
            raise UserError(_("The from date must not be after the to date."))
        if (date_to - date_from).days >= MAX_DAYS:
            raise UserError(_("The period can be at most one year."))
        if layout not in dict(REPORT_LAYOUTS):
            raise UserError(_("Unknown layout."))
        get_month = self._attendance_month if kind == 'attendance' else self._overtime_month
        employees = employees.sudo().sorted('name')
        months = []
        columns = dict(COLUMNS[kind])
        if layout == 'day':
            # one list for the whole period, a line per day (and employee), plus a total per employee
            summaries, all_rows = [], []
            for employee in employees:
                rows, summary = get_month(employee, date_from, date_to)
                if rows:
                    all_rows += rows
                    summaries.append(summary)
            rows = self._day_rows(kind, all_rows)
            if kind == 'overtime':
                columns['detail'] = columns['day']
            months = [{'label': _("Day wise"), 'summary': summaries,
                       'details': [{'employee': _("Day wise"), 'rows': rows}] if rows else []}]
            return {
                'kind': kind,
                'title': _("Attendance Report") if kind == 'attendance' else _("Overtime Report"),
                'period': '%s - %s' % (date_from.strftime('%d %b %Y'), date_to.strftime('%d %b %Y')),
                'months': months, 'columns': columns,
            }
        for first, last, label in self._months(date_from, date_to):
            summaries, details = [], []
            for employee in employees:
                rows, summary = get_month(employee, first, last)
                if rows:
                    details.append({'employee': employee.name, 'rows': rows})
                    summaries.append(summary)
            months.append({'label': label, 'summary': summaries, 'details': details})
        return {
            'kind': kind,
            'title': _("Attendance Report") if kind == 'attendance' else _("Overtime Report"),
            'period': '%s - %s' % (date_from.strftime('%d %b %Y'), date_to.strftime('%d %b %Y')),
            'months': months,
            'columns': COLUMNS[kind],
        }

    @api.model
    def _xlsx(self, data):
        import xlsxwriter

        output = io.BytesIO()
        # typed text (e.g. a reason starting with "=") must never become a formula
        book = xlsxwriter.Workbook(output, {'in_memory': True, 'strings_to_formulas': False,
                                            'strings_to_urls': False})
        title = book.add_format({'bold': True, 'font_size': 14})
        month_fmt = book.add_format({'bold': True, 'font_size': 12})
        head = book.add_format({'bold': True, 'bg_color': '#1F4E78', 'font_color': '#FFFFFF', 'border': 1})
        formats = {'text': book.add_format({'border': 1}), 'number': book.add_format({'border': 1}),
                   'hours': book.add_format({'border': 1, 'num_format': '[h]:mm'})}
        for name, part in (('Summary', 'summary'), ('Details', 'detail')):
            sheet = book.add_worksheet(name)
            columns = data['columns'][part]
            for col, column in enumerate(columns):
                sheet.set_column(col, col, column[3])
            sheet.write(0, 0, data['title'], title)
            sheet.write(1, 0, data['period'])
            line = 3
            for month in data['months']:
                rows = month['summary'] if part == 'summary' else \
                    [row for block in month['details'] for row in block['rows']]
                sheet.write(line, 0, month['label'], month_fmt)
                line += 1
                for col, column in enumerate(columns):
                    sheet.write(line, col, column[1], head)
                line += 1
                for row in rows:
                    for col, (key, _label, ctype, _width) in enumerate(columns):
                        value = row[key] / 24.0 if ctype == 'hours' else row[key]
                        sheet.write(line, col, value, formats[ctype])
                    line += 1
                if not rows:
                    sheet.write(line, 0, _("No records"))
                    line += 1
                line += 1
            sheet.set_landscape()
            sheet.fit_to_pages(1, 0)
        book.close()
        return output.getvalue()

    @api.model
    def _pdf(self, data, company):
        text = dict(data, months=[{
            'label': month['label'],
            'summary': [self._printable(data['columns']['summary'], row) for row in month['summary']],
            'details': [{'employee': block['employee'],
                         'rows': [self._printable(data['columns']['detail'], row) for row in block['rows']]}
                        for block in month['details']],
        } for month in data['months']])
        pdf, _format = self.env['ir.actions.report'].sudo()._render_qweb_pdf(
            'jwt_provider2.action_report_time', company.ids, data={'report': text})
        return pdf

    @api.model
    def _printable(self, columns, row):
        return [_hm(row[key]) if ctype == 'hours' else row[key] for key, _label, ctype, _width in columns]

    @api.model
    def _render(self, kind, file_format, employees, date_from, date_to, company, layout='day'):
        """Returns (content, file_name, mimetype)."""
        data = self._data(kind, employees, date_from, date_to, layout)
        content = self._xlsx(data) if file_format == 'xlsx' else self._pdf(data, company)
        name = '%s-Report-%s-to-%s.%s' % (kind.title(), date_from.isoformat(), date_to.isoformat(), file_format)
        return content, name, MIMETYPES[file_format]


class MechTimeReportWizard(models.TransientModel):
    _name = 'mech.time.report.wizard'
    _description = 'Download Attendance / Overtime Report'

    report_kind = fields.Selection(REPORT_KINDS, string="Report", required=True, default='attendance')
    layout = fields.Selection(REPORT_LAYOUTS, string="Layout", required=True, default='day')
    date_from = fields.Date(string="From", required=True,
                            default=lambda self: fields.Date.context_today(self).replace(day=1))
    date_to = fields.Date(string="To", required=True, default=fields.Date.context_today)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company,
                                 domain=lambda self: [('id', 'in', self.env.companies.ids)])
    employee_ids = fields.Many2many('hr.employee', string="Employees",
                                    domain="[('company_id', '=', company_id)]",
                                    help="Leave empty for all employees of the company.")

    def _download(self, file_format):
        self.ensure_one()
        if self.company_id not in self.env.user.company_ids:
            raise UserError(_("You don't have access to this company."))
        employees = self.employee_ids.filtered(lambda e: e.company_id == self.company_id) \
            if self.employee_ids else self.env['hr.employee'].search([('company_id', '=', self.company_id.id)])
        content, name, mimetype = self.env['mech.time.report']._render(
            self.report_kind, file_format, employees, self.date_from, self.date_to, self.company_id,
            self.layout)
        attachment = self.env['ir.attachment'].create({
            'name': name, 'raw': content, 'mimetype': mimetype,
            'res_model': self._name, 'res_id': self.id,
        })
        return {'type': 'ir.actions.act_url', 'target': 'self',
                'url': '/web/content/%d?download=true' % attachment.id}

    def action_download_pdf(self):
        return self._download('pdf')

    def action_download_xlsx(self):
        return self._download('xlsx')

# -*- coding: utf-8 -*-
"""
MechSculpt ESS - helpers shared by the leave, overtime and payslip APIs.

Display helpers return the exact strings the Figma screens show, e.g.
    _hm_display(4.1667)            -> "4h 10m"
    _time_range_display(18:00, 18:40) -> "6:00 – 6:40 PM"
    _format_amount(332350, INR)    -> "₹3,32,350"
so every app (Android / iOS) shows the same text. The raw values are always sent as well.
"""
import logging
import re
import time
from datetime import datetime
from urllib.parse import quote

import pytz
from markupsafe import Markup, escape

from odoo import fields
from odoo.http import request

from .api_mech import _response

_logger = logging.getLogger(__name__)

ISO_DATE = re.compile(r'\d{4}-\d{2}-\d{2}')
HHMM = re.compile(r'([01]?\d|2[0-3]):([0-5]\d)')

EMAIL_MAX_PER_HOUR = 10          # payslip / statement e-mails one employee may trigger per hour
_email_hits = {}                 # employee_id -> times (kept in memory, like the PIN counters)

# Odoo colour index (0-11, the colour picker of a time type) -> hex, for the app's icons
ODOO_COLORS = {
    0: '#9E9E9E', 1: '#F06050', 2: '#F4A460', 3: '#F7CD1F', 4: '#6CC1ED', 5: '#814968',
    6: '#EB7E7F', 7: '#2C8397', 8: '#475577', 9: '#D6145F', 10: '#30C381', 11: '#9365B8',
}


# ---------------------------------------------------------------------------
# employee
# ---------------------------------------------------------------------------
def _employee_code(employee):
    '''"EMP-0142": HRMS employee no., else registration number, else badge.'''
    emp = employee.sudo()
    for name in ('hrms_employee_no', 'registration_number', 'barcode'):
        if name in emp._fields and emp[name]:
            return emp[name]
    return None


def _employee_header(employee):
    '''The "Arun Kumar · EMP-0142" line under each screen title.'''
    code = _employee_code(employee)
    return {
        'id': employee.id,
        'name': employee.name,
        'code': code,
        'subtitle': ' · '.join(p for p in (employee.name, code) if p),
        'jobTitle': employee.job_title or employee.job_id.name or None,
        'department': employee.department_id.name or None,
        'company': {'id': employee.company_id.id, 'name': employee.company_id.name},
    }


def _tz(employee):
    return pytz.timezone(employee._get_tz() or employee.tz or 'UTC')


def _local_today(employee):
    return pytz.utc.localize(fields.Datetime.now()).astimezone(_tz(employee)).date()


def _to_local(employee, utc_naive):
    return pytz.utc.localize(utc_naive).astimezone(_tz(employee)) if utc_naive else None


def _to_utc(employee, local_naive):
    return _tz(employee).localize(local_naive).astimezone(pytz.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------------
# parsing
# ---------------------------------------------------------------------------
def _parse_date(value):
    '''Strict YYYY-MM-DD. Returns a date or None.'''
    value = str(value or '').strip()
    if not ISO_DATE.fullmatch(value):
        return None
    try:
        return datetime.strptime(value, '%Y-%m-%d').date()
    except ValueError:
        return None


def _parse_hhmm(value):
    '''"18:40" -> 18.6667 (float hour). Returns None when invalid.'''
    match = HHMM.fullmatch(str(value or '').strip())
    if not match:
        return None
    return int(match.group(1)) + int(match.group(2)) / 60.0


def _int_param(kw, name, default=None):
    '''(value, None) or (None, error_response).'''
    raw = str(kw.get(name) or '').strip()
    if not raw:
        return default, None
    if not raw.isdigit():
        return None, _response(False, 400, {'message': "%s must be a number" % name})
    return int(raw), None


# ---------------------------------------------------------------------------
# display
# ---------------------------------------------------------------------------
def _round(value, digits=2):
    return round(value or 0.0, digits)


def _hm_display(hours):
    '''0 -> "0h", 0.6667 -> "40m", 1 -> "1h 00m", 4.1667 -> "4h 10m".'''
    minutes = int(round((hours or 0.0) * 60))
    if minutes <= 0:
        return '0h'
    h, m = divmod(minutes, 60)
    if not h:
        return '%dm' % m
    return '%dh %02dm' % (h, m)


def _float_hhmm(hour):
    '''8.5 -> "08:30"'''
    if hour is None:
        return None
    minutes = int(round(hour * 60))
    return '%02d:%02d' % (minutes // 60 % 24, minutes % 60)


def _time12(value, with_suffix=True):
    '''datetime / time -> "6:40 PM" (or "6:40").'''
    text = '%d:%02d' % ((value.hour % 12) or 12, value.minute)
    return '%s %s' % (text, 'AM' if value.hour < 12 else 'PM') if with_suffix else text


def _time_range_display(start, end):
    '''"6:00 – 6:40 PM", or "11:30 AM – 1:00 PM" when the half of the day changes.'''
    if not start:
        return None
    if not end:
        return '%s – …' % _time12(start)
    same_half = (start.hour < 12) == (end.hour < 12) and start.date() == end.date()
    return '%s – %s' % (_time12(start, with_suffix=not same_half), _time12(end))


def _day_display(day):
    '''"Thu, 5 Nov"'''
    return '%s, %d %s' % (day.strftime('%a'), day.day, day.strftime('%b')) if day else None


def _short_date(day, today=None):
    '''"10 Nov", with the year when it is not this year ("10 Nov 2025").'''
    if not day:
        return None
    text = '%d %s' % (day.day, day.strftime('%b'))
    if today and day.year != today.year:
        text += ' %d' % day.year
    return text


def _date_range_display(first, last, today=None):
    '''"Thu 12 – Fri 13 Nov", "Fri 28 Nov – Tue 2 Dec", "Thu 12 Nov".'''
    if not first:
        return None
    last = last or first
    year = '' if not today or (first.year == today.year and last.year == today.year) else ' %d' % last.year
    if first == last:
        return '%s %d %s%s' % (first.strftime('%a'), first.day, first.strftime('%b'), year)
    if (first.year, first.month) == (last.year, last.month):
        return '%s %d – %s %d %s%s' % (first.strftime('%a'), first.day, last.strftime('%a'), last.day,
                                       last.strftime('%b'), year)
    first_year = ' %d' % first.year if first.year != last.year else ''
    return '%s %d %s%s – %s %d %s%s' % (first.strftime('%a'), first.day, first.strftime('%b'), first_year,
                                         last.strftime('%a'), last.day, last.strftime('%b'), year)


def _ordinal(number):
    if 10 <= number % 100 <= 20:
        suffix = 'th'
    else:
        suffix = {1: 'st', 2: 'nd', 3: 'rd'}.get(number % 10, 'th')
    return '%d%s' % (number, suffix)


def _group_digits(integer_text, indian):
    if not indian or len(integer_text) <= 3:
        return '{:,}'.format(int(integer_text))
    head, tail = integer_text[:-3], integer_text[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return ','.join(groups + [tail])


def _format_amount(amount, currency):
    '''
    48250 INR -> "₹48,250", 332350 INR -> "₹3,32,350" (lakh grouping), 1234.5 SGD -> "S$1,234.50".
    Decimals are shown only when the amount has paise / cents.
    '''
    amount = round(amount or 0.0, 2)
    negative = amount < 0
    amount = abs(amount)
    integer = int(amount)
    cents = int(round((amount - integer) * 100))
    if cents == 100:
        integer, cents = integer + 1, 0
    indian = bool(currency) and currency.name == 'INR'
    text = _group_digits(str(integer), indian)
    if cents:
        text += '.%02d' % cents
    symbol = (currency.symbol or currency.name or '') if currency else ''
    if currency and currency.name == 'SGD':
        symbol = 'S$'
    if currency and currency.position == 'after':
        text = '%s %s' % (text, symbol)
    else:
        text = '%s%s' % (symbol, text)
    return '-' + text if negative else text


def _money(amount, currency):
    return {'amount': _round(amount), 'display': _format_amount(amount, currency)}


def _currency_data(currency):
    return {'code': currency.name, 'symbol': currency.symbol} if currency else None


# ---------------------------------------------------------------------------
# PDF + e-mail
# ---------------------------------------------------------------------------
def _render_pdf(report_refs, res_ids, data=None):
    '''
    Render the first report of ``report_refs`` (xml ids) that exists.

    Returns (pdf_bytes, report) or (None, None).
    '''
    Report = request.env['ir.actions.report'].sudo()
    for ref in report_refs:
        report = request.env.ref(ref, raise_if_not_found=False)
        if not report:
            continue
        pdf, _fmt = Report._render_qweb_pdf(ref, res_ids, data=data)
        return pdf, report
    return None, None


def _safe_filename(text):
    text = re.sub(r'[^A-Za-z0-9 ._-]+', '', str(text or '')).strip().replace(' ', '-')
    return text or 'document'


def _pdf_response(pdf, filename, download=False):
    filename = _safe_filename(filename)
    if not filename.lower().endswith('.pdf'):
        filename += '.pdf'
    disposition = '%s; filename="%s"; filename*=UTF-8\'\'%s' % (
        'attachment' if download else 'inline', filename, quote(filename))
    return request.make_response(pdf, headers=[
        ('Content-Type', 'application/pdf'),
        ('Content-Length', str(len(pdf))),
        ('Content-Disposition', disposition),
        ('Cache-Control', 'no-store'),
    ])


def _employee_email(employee, which=None):
    '''
    E-mail a document goes to: only an address saved on the employee, never one typed in the app.
    which = "work" (default) or "private". Returns (email, None) or (None, error_response).
    '''
    emp = employee.sudo()
    which = str(which or 'work').strip().lower()
    if which not in ('work', 'private'):
        return None, _response(False, 400, {'message': "send_to must be work or private"})
    work = emp.work_email or None
    private = emp.private_email if 'private_email' in emp._fields else None
    email = (private or None) if which == 'private' else (work or private)
    if not email:
        return None, _response(False, 400, {
            'message': "No e-mail address is saved on your profile. Please contact HR"})
    return email, None


def _email_rate_limited(employee):
    now = time.time()
    hits = [t for t in _email_hits.get(employee.id, []) if now - t < 3600]
    _email_hits[employee.id] = hits
    if len(hits) >= EMAIL_MAX_PER_HOUR:
        return _response(False, 429, {
            'message': "You have sent too many e-mails. Please try again in an hour"})
    hits.append(now)
    return None


def _mask_email(email):
    '''arun@mechsculpt.com -> a***@mechsculpt.com'''
    if not email or '@' not in email:
        return email
    name, domain = email.split('@', 1)
    return '%s***@%s' % (name[:1], domain)


def _send_document_email(employee, email_to, subject, intro, files, res_model, res_id):
    '''
    Queue an e-mail with attachments to the employee.

    files = [(filename, content)] for PDFs, or [(filename, content, mimetype)] for other files
    (e.g. an Excel report). The mail queue sends it within a minute.
    '''
    company = employee.company_id.sudo()
    Attachment = request.env['ir.attachment'].sudo()
    attachments = Attachment
    for item in files:
        filename, content = item[0], item[1]
        mimetype = item[2] if len(item) > 2 else 'application/pdf'
        name = _safe_filename(filename)
        extension = '.xlsx' if mimetype.endswith('spreadsheetml.sheet') else '.pdf'
        if not name.lower().endswith(extension):
            name += extension
        attachments |= Attachment.create({
            'name': name,
            'raw': content,
            'mimetype': mimetype,
            'res_model': res_model,
            'res_id': res_id,
        })
    body = Markup(
        '<div style="font-size:14px;">'
        '<p>Dear %s,</p><p>%s</p>'
        '<p>This e-mail was sent at your request from the %s employee app.</p>'
        '<p>Regards,<br/>%s HR</p></div>'
    ) % (escape(employee.name or ''), escape(intro), escape(company.name or ''), escape(company.name or ''))
    vals = {
        'subject': subject,
        'body_html': body,
        'email_to': email_to,
        'auto_delete': True,
        'attachment_ids': [(6, 0, attachments.ids)],
        'model': res_model,
        'res_id': res_id,
    }
    if company.email:
        vals['email_from'] = company.email_formatted or company.email
    mail = request.env['mail.mail'].sudo().create(vals)
    _logger.info("ESS e-mail queued: %s to employee %s (id %s), mail id %s",
                 subject, employee.name, employee.id, mail.id)
    return mail


# API value (same as the vendors) -> value of hr.expense.gst_status (paseo_ms_expense)
EXPENSE_GST_VALUES = {'GST': 'gst', 'NONGST': 'non_gst'}


def _gst_status(value):
    """"GST", "NONGST" (also "non gst", "NON_GST") or None for anything else."""
    text = re.sub(r'[\s_-]', '', str(value or '')).upper()
    return text if text in ('GST', 'NONGST') else None

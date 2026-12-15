import math
import re

from odoo import http, fields
from odoo.http import request
from odoo.tools import html2plaintext


def _response(success, status_code, data):
    return {
        'success': success,
        'statusCode': status_code,
        'data': data,
    }


def _fmt_dt(value):
    return value.strftime('%Y-%m-%d %H:%M:%S') if value else None


def _fmt_date(value):
    return value.strftime('%Y-%m-%d') if value else None


def _plain(html):
    """HTML -> one line of plain text."""
    if not html:
        return ''
    return re.sub(r'\s+', ' ', html2plaintext(html)).strip()


def _check_items(html):
    """Check points (HTML) -> list of strings, one per list item or per line."""
    if not html:
        return []
    items = []
    try:
        from lxml import html as lhtml
        root = lhtml.fromstring(html)
        items = [' '.join(li.text_content().split()) for li in root.iter('li')]
        items = [i for i in items if i]
    except Exception:
        items = []
    if not items:
        items = [line.strip() for line in html2plaintext(html).splitlines() if line.strip()]
    return items


def _my_status(line):
    if line.ack_date:
        return 'acknowledged'
    if line.read_date:
        return 'read'
    return 'unread'


def _get_employee(kw):
    """Find the employee from emp_pin + log_company_id.
    :return: (employee, None) or (None, error response)"""
    emp_pin = (kw.get('emp_pin') or '').strip()
    if not emp_pin:
        return None, _response(False, 400, {'message': 'emp_pin is required'})

    try:
        company_id = int(kw.get('log_company_id') or 0)
    except (TypeError, ValueError):
        company_id = 0
    if company_id <= 0:
        return None, _response(False, 400, {'message': 'log_company_id is required'})

    employee = request.env['hr.employee'].sudo().search([
        ('company_id', '=', company_id),
        '|',
        ('pin', '=', emp_pin),
        ('barcode', '=', emp_pin),
    ], limit=1)
    if not employee:
        return None, _response(False, 404, {
            'message': 'Employee not found for this PIN and company'
        })
    return employee, None


def _visible(employee):
    """Published announcements that reached this employee.
    :return: (announcements recordset, {announcement_id: recipient line})"""
    Line = request.env['hr.announcement.read'].sudo()
    lines = Line.search([
        ('employee_id', '=', employee.id),
        ('announcement_id.state', '=', 'published'),
        ('announcement_id.publication_state', '=', 'published'),
        ('announcement_id.company_id', '=', employee.company_id.id),
        # To send only approved announcements, also add:
        # ('announcement_id.approval_state', '=', 'approved'),
    ])
    by_ann = {line.announcement_id.id: line for line in lines}

    Announcement = request.env['hr.announcement'].sudo()
    announcements = Announcement.search([
        ('id', 'in', list(by_ann)),
        '|',
        ('date_end', '=', False),
        ('date_end', '>=', fields.Date.today()),
    ])  # model order: pinned first, then newest
    return announcements, by_ann


def _base_info(ann, line):
    return {
        'id': ann.id,
        'title': ann.name,
        'type_id': ann.master_id.id if ann.master_id else None,
        'type': ann.master_id.name if ann.master_id else None,
        'pinned': bool(ann.pinned),
        'requires_ack': bool(ann.requires_ack),
        'my_status': _my_status(line),
        'is_new': not line.read_date,
        'published_by': ann.create_uid.name if ann.create_uid else None,
        'date': _fmt_dt(ann.date_published or ann.date_start),
        'date_end': _fmt_date(ann.date_end),
    }


class MechAnnouncementAPI(http.Controller):

    # ================= LIST =================
    @http.route(
        '/api/mech/announcements',
        type='jsonrpc',
        auth='public',
        methods=['POST'],
        csrf=False,
        cors='*',
    )
    def get_announcements(self, **kw):

        employee, error = _get_employee(kw)
        if error:
            return error

        try:
            limit = int(kw.get('limit') or 80)
            offset = int(kw.get('offset') or 0)
            type_id = int(kw.get('type_id') or 0)
        except (TypeError, ValueError):
            return _response(False, 400, {
                'message': 'limit, offset and type_id must be numbers'
            })

        announcements, by_ann = _visible(employee)

        # Chip counts (All / HR / Safety ...) always use the full list
        categories = {}
        for ann in announcements:
            if ann.master_id:
                cat = categories.setdefault(
                    ann.master_id.id,
                    {'id': ann.master_id.id, 'name': ann.master_id.name, 'count': 0},
                )
                cat['count'] += 1

        total_count = len(announcements)
        new_count = len([a for a in announcements if not by_ann[a.id].read_date])

        if type_id:
            announcements = announcements.filtered(
                lambda a: a.master_id.id == type_id
            )

        result = []
        for ann in announcements[offset:offset + limit]:
            info = _base_info(ann, by_ann[ann.id])
            summary = _plain(ann.body)
            info['summary'] = (summary[:120].rstrip() + '...') if len(summary) > 120 else summary
            result.append(info)

        return _response(True, 200, {
            'announcements': result,
            'count': len(result),
            'total_count': total_count,
            'new_count': new_count,
            'categories': list(categories.values()),
        })

    # ================= DETAIL =================
    @http.route(
        '/api/mech/announcement/detail',
        type='jsonrpc',
        auth='public',
        methods=['POST'],
        csrf=False,
        cors='*',
    )
    def get_announcement_detail(self, **kw):

        employee, error = _get_employee(kw)
        if error:
            return error

        try:
            announcement_id = int(kw.get('announcement_id') or 0)
        except (TypeError, ValueError):
            announcement_id = 0
        if announcement_id <= 0:
            return _response(False, 400, {
                'message': 'announcement_id is required'
            })

        announcements, by_ann = _visible(employee)
        ann = announcements.filtered(lambda a: a.id == announcement_id)
        if not ann:
            return _response(False, 404, {
                'message': 'Announcement not found'
            })

        # Opening the announcement marks it as read
        line = by_ann[ann.id]
        if not line.read_date:
            line.write({'read_date': fields.Datetime.now()})

        info = _base_info(ann, line)

        body_text = _plain(ann.body)
        ICP = request.env['ir.config_parameter'].sudo()
        base_url = ICP.get_str('web.base.url', '') or ''

        attachments = []
        for att in ann.attachment_ids.sudo():
            token = att.generate_access_token()[0]
            attachments.append({
                'id': att.id,
                'name': att.name,
                'mimetype': att.mimetype,
                'size': att.file_size,
                'url': '%s/web/content/%s?download=true&access_token=%s' % (
                    base_url, att.id, token
                ),
            })

        info.update({
            'company_name': ann.company_id.name,
            'read_minutes': max(1, math.ceil(len(body_text.split()) / 200)),
            'body': ann.body or '',
            'body_text': body_text,
            'check_points': _check_items(ann.check_points),
            'check_points_html': ann.check_points or '',
            'attachments': attachments,
            'read_date': _fmt_dt(line.read_date),
            'ack_date': _fmt_dt(line.ack_date),
        })

        return _response(True, 200, {
            'announcement': info,
        })

    # ================= ACKNOWLEDGE =================
    @http.route(
        '/api/mech/announcement/acknowledge',
        type='jsonrpc',
        auth='public',
        methods=['POST'],
        csrf=False,
        cors='*',
    )
    def acknowledge_announcement(self, **kw):

        employee, error = _get_employee(kw)
        if error:
            return error

        try:
            announcement_id = int(kw.get('announcement_id') or 0)
        except (TypeError, ValueError):
            announcement_id = 0
        if announcement_id <= 0:
            return _response(False, 400, {
                'message': 'announcement_id is required'
            })

        announcements, by_ann = _visible(employee)
        ann = announcements.filtered(lambda a: a.id == announcement_id)
        if not ann:
            return _response(False, 404, {
                'message': 'Announcement not found'
            })

        line = by_ann[ann.id]

        if line.ack_date:
            return _response(True, 200, {
                'message': 'Announcement already acknowledged',
                'announcement_id': ann.id,
                'my_status': 'acknowledged',
                'read_date': _fmt_dt(line.read_date),
                'ack_date': _fmt_dt(line.ack_date),
            })

        now = fields.Datetime.now()
        vals = {'ack_date': now}
        if not line.read_date:
            vals['read_date'] = now
        line.write(vals)

        return _response(True, 200, {
            'message': 'Announcement acknowledged',
            'announcement_id': ann.id,
            'my_status': 'acknowledged',
            'read_date': _fmt_dt(line.read_date),
            'ack_date': _fmt_dt(line.ack_date),
        })

    
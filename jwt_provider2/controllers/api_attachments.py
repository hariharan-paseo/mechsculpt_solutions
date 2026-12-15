# -*- coding: utf-8 -*-
"""
MechSculpt ESS - attachment preview pop-up and full view (new in 20.0.1.8.0)

GET /api/mech/attachments/<id>            Bearer: name, mimetype, size, created_on, page_count (PDF),
                                          preview_url, download_url
GET /api/mech/attachments/<id>/preview    Bearer: image of the file for the pop-up
                                          (photo resized to max 1080 px, or a PDF page as JPG; ?page=2)
GET /api/mech/attachments/<id>/content    the original file (Download, Full view, Open in another app).
                                          Bearer token, or the signed download_url (short expiry, works
                                          without the header so the phone's share sheet can open it).
                                          ?download=1 for a download.

Uploading a file to an RFQ is done with the CRM update API (section 17, "attachments"), which
already checks the file type and the 10 MB limit, so there is no separate upload route.

Only files the employee may read are served: files of the employee's own RFQs (same rule as the
CRM APIs), of the employee's own leave requests and of the employee's own expenses.
Anything else answers 404.
"""
import hashlib
import hmac
import logging
import os
import shutil
import subprocess
import tempfile
import time

from odoo import http
from odoo.http import request
from odoo.tools.image import image_process

from .api_mech import _response, _json_api
from .api_employee import _current_employee, _iso, _to_bool, _request_token
from .api_ess_common import _to_local

_logger = logging.getLogger(__name__)

SIGNED_URL_SECONDS = 15 * 60          # "Signed URL, short expiry"
PREVIEW_MAX_PX = 1080
IMAGE_MIMETYPES = ('image/jpeg', 'image/png', 'image/gif', 'image/webp', 'image/bmp')
FILE_TYPE_LABELS = {
    'application/pdf': 'PDF', 'image/jpeg': 'JPG', 'image/png': 'PNG', 'image/gif': 'GIF',
    'image/webp': 'WEBP', 'image/bmp': 'BMP', 'image/heic': 'HEIC', 'image/heif': 'HEIF',
    'text/csv': 'CSV', 'text/plain': 'TXT',
    'application/msword': 'DOC',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document': 'DOCX',
    'application/vnd.ms-excel': 'XLS',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': 'XLSX',
}


# ---------------------------------------------------------------------------
# access
# ---------------------------------------------------------------------------
def _can_read(attachment, employee):
    '''True when the employee may open this file (see the module docstring).'''
    if not attachment or attachment.res_field or not attachment.res_id:
        return False
    if attachment.res_model == 'crm.lead':
        from .api_crm import _scope_domain          # late import: api_crm imports this module
        return bool(request.env['crm.lead'].sudo().with_context(active_test=False).search_count(
            _scope_domain(employee) + [('id', '=', attachment.res_id)], limit=1))
    if attachment.res_model in ('hr.leave', 'hr.expense'):
        record = request.env[attachment.res_model].sudo().browse(attachment.res_id).exists()
        return bool(record) and record.employee_id == employee
    return False


def _find_attachment(attachment_id, employee):
    attachment = request.env['ir.attachment'].sudo().browse(int(attachment_id)).exists()
    if not _can_read(attachment, employee):
        return None, _response(False, 404, {'message': "File not found"})
    return attachment, None


def _secret():
    return request.env['ir.config_parameter'].sudo().get_str('database.secret') or ''


def _signature(attachment_id, employee_id, expires):
    message = ('%s:%s:%s' % (attachment_id, employee_id, expires)).encode()
    return hmac.new(_secret().encode(), message, hashlib.sha256).hexdigest()


def _signed_content_url(attachment, employee, download=False):
    expires = int(time.time()) + SIGNED_URL_SECONDS
    url = '/api/mech/attachments/%d/content?e=%d&exp=%d&sig=%s' % (
        attachment.id, employee.id, expires, _signature(attachment.id, employee.id, expires))
    return url + ('&download=1' if download else ''), expires


def _size_display(size):
    size = float(size or 0)
    for unit in ('B', 'KB', 'MB', 'GB'):
        if size < 1024 or unit == 'GB':
            return ('%d %s' % (size, unit)) if unit == 'B' else ('%.1f %s' % (size, unit))
        size /= 1024.0


def _previewable(attachment):
    return attachment.mimetype in IMAGE_MIMETYPES or attachment.mimetype == 'application/pdf'


def attachment_links(attachment, employee):
    '''Extra keys of an attachment item (CRM details, update, create) for the preview pop-up.'''
    download_url, expires = _signed_content_url(attachment, employee, download=True)
    created = _to_local(employee, attachment.create_date) if attachment.create_date else None
    return {
        'created_on': created.date().isoformat() if created else None,
        'createdOnDisplay': created.strftime('%d %b %Y') if created else None,
        'fileType': FILE_TYPE_LABELS.get(attachment.mimetype)
        or (attachment.name.rsplit('.', 1)[-1].upper() if '.' in (attachment.name or '') else 'FILE'),
        'sizeDisplay': _size_display(attachment.file_size),
        'previewable': _previewable(attachment),
        'meta_url': '/api/mech/attachments/%d' % attachment.id,
        'preview_url': '/api/mech/attachments/%d/preview' % attachment.id if _previewable(attachment) else None,
        'content_url': '/api/mech/attachments/%d/content' % attachment.id,
        'download_url': download_url,
        'download_url_expires_at': _iso_ts(expires),
    }


def _iso_ts(timestamp):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(timestamp))


# ---------------------------------------------------------------------------
# PDF helpers (page count, page as image)
# ---------------------------------------------------------------------------
def _pdf_page_count(raw):
    try:
        try:
            from odoo.tools.pdf import PdfReader
        except ImportError:                                     # older pypdf / PyPDF2 naming
            from odoo.tools.pdf import PdfFileReader as PdfReader
        import io
        return len(PdfReader(io.BytesIO(raw)).pages)
    except Exception:
        _logger.info("PDF page count could not be read", exc_info=True)
        return None


def _pdf_page_image(raw, page_index):
    '''JPG bytes of one PDF page (0-based), or None when no renderer is available.
    Uses PyMuPDF when installed, else the pdftoppm command (poppler-utils).'''
    try:
        import fitz                                            # PyMuPDF
        with fitz.open(stream=raw, filetype='pdf') as doc:
            if page_index >= doc.page_count:
                return None
            page = doc.load_page(page_index)
            zoom = PREVIEW_MAX_PX / max(page.rect.width, page.rect.height, 1)
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
            return pix.tobytes('jpg')
    except ImportError:
        pass
    except Exception:
        _logger.warning("PDF preview with PyMuPDF failed", exc_info=True)
        return None

    binary = shutil.which('pdftoppm')
    if not binary:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        source = os.path.join(tmp, 'in.pdf')
        with open(source, 'wb') as fh:
            fh.write(raw)
        page = str(page_index + 1)
        try:
            subprocess.run([binary, '-jpeg', '-f', page, '-l', page, '-scale-to', str(PREVIEW_MAX_PX),
                            '-singlefile', source, os.path.join(tmp, 'out')],
                           check=True, timeout=30, capture_output=True)
        except (subprocess.SubprocessError, OSError):
            _logger.warning("PDF preview with pdftoppm failed", exc_info=True)
            return None
        target = os.path.join(tmp, 'out.jpg')
        if not os.path.exists(target):
            return None
        with open(target, 'rb') as fh:
            return fh.read()


def _image_response(raw, mimetype):
    return request.make_response(raw, headers=[
        ('Content-Type', mimetype),
        ('Content-Length', str(len(raw))),
        ('Cache-Control', 'private, max-age=600'),
    ])


# ---------------------------------------------------------------------------
# controller
# ---------------------------------------------------------------------------
class MechAttachmentController(http.Controller):

    @http.route('/api/mech/attachments/<int:attachment_id>', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def attachment_meta(self, attachment_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        attachment, error = _find_attachment(attachment_id, employee)
        if error:
            return error
        page_count = _pdf_page_count(bytes(attachment.raw)) if attachment.mimetype == 'application/pdf' else None
        return _response(True, 200, {
            'message': "File details fetched successfully",
            'id': attachment.id,
            'name': attachment.name,
            'mimetype': attachment.mimetype,
            'size': attachment.file_size,
            'createdAt': _iso(attachment.create_date),
            'page_count': page_count,
            'res_model': attachment.res_model,
            'res_id': attachment.res_id,
            **attachment_links(attachment, employee),
        })

    @http.route('/api/mech/attachments/<int:attachment_id>/preview', type='http', auth='public',
                methods=['GET'], csrf=False, cors='*', save_session=False)
    @_json_api
    def attachment_preview(self, attachment_id, **kw):
        record, employee, error = _current_employee(kw)
        if error:
            return error
        attachment, error = _find_attachment(attachment_id, employee)
        if error:
            return error

        if attachment.mimetype in IMAGE_MIMETYPES:
            raw = bytes(attachment.raw)
            try:
                is_jpeg = attachment.mimetype == 'image/jpeg'
                preview = image_process(raw, size=(PREVIEW_MAX_PX, PREVIEW_MAX_PX),
                                        output_format='JPEG' if is_jpeg else '')
                return _image_response(preview, attachment.mimetype)
            except Exception:
                _logger.warning("Preview of attachment %s failed, sending the original", attachment.id,
                                exc_info=True)
                return _image_response(raw, attachment.mimetype)

        if attachment.mimetype == 'application/pdf':
            page = str(kw.get('page') or '1').strip()
            if not page.isdigit() or int(page) < 1:
                return _response(False, 400, {'message': "page must be a number starting from 1"})
            image = _pdf_page_image(bytes(attachment.raw), int(page) - 1)
            if image:
                return _image_response(image, 'image/jpeg')
            return _response(False, 415, {'message': "No preview for this file. Please use Full view or Download",
                                          'previewAvailable': False})

        return _response(False, 415, {'message': "No preview for this file type. Please download it",
                                      'previewAvailable': False})

    @http.route('/api/mech/attachments/<int:attachment_id>/content', type='http', auth='public',
                methods=['GET'], csrf=False, cors='*', save_session=False)
    @_json_api
    def attachment_content(self, attachment_id, **kw):
        if _request_token(kw):
            record, employee, error = _current_employee(kw)
            if error:
                return error
        else:
            # signed URL from download_url: e (employee), exp (unix time), sig
            employee_id, expires, sig = (str(kw.get(k) or '').strip() for k in ('e', 'exp', 'sig'))
            if not (employee_id.isdigit() and expires.isdigit() and sig):
                return _response(False, 401, {'message': "Access token is missing. Please login again"})
            if int(expires) < time.time():
                return _response(False, 401, {'message': "This link has expired. Please open the file again"})
            if not hmac.compare_digest(sig, _signature(attachment_id, int(employee_id), int(expires))):
                return _response(False, 401, {'message': "Invalid link"})
            employee = request.env['hr.employee'].sudo().browse(int(employee_id)).exists()
            if not employee or not employee.active:
                return _response(False, 403, {'message': "Your employee profile is archived. Please contact HR"})

        attachment, error = _find_attachment(attachment_id, employee)
        if error:
            return error
        stream = request.env['ir.binary']._get_stream_from(attachment)
        return stream.get_response(as_attachment=_to_bool(kw.get('download')))

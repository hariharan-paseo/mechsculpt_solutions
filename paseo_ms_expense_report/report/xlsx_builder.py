"""Pure-python Excel builder (no Odoo dependency) for the Expense Tax Report."""
import base64
import io
from datetime import date, datetime

import xlsxwriter

NAVY = '#1F497D'
GREY_TEXT = '#595959'
BORDER = '#BFBFBF'
ZEBRA = '#F3F6FA'
TOTAL_BG = '#E8EDF4'

HEADERS = [
    'Voucher No.', 'Date', 'Cost Classification', 'Expense Description',
    'Vendor / Supplier', 'Fiscal Status', 'Withholding Tax (PPh)',
    'Gross Amount ({cur})', 'WHT Rate', 'WHT Deducted ({cur})', 'Net Paid ({cur})',
]
WIDTHS = [16, 14, 26, 40, 32, 20, 22, 20, 12, 20, 22]
HEADER_ROW = 6          # 0-based -> Excel row 7
FIRST_DATA_ROW = 7      # 0-based -> Excel row 8
TEMPLATE_ROWS = 23
MONEY = '#,##0;[Red](#,##0);"-"'


def _logo_image(logo_b64, max_w=112, max_h=72):
    """Return (stream, x_scale, y_scale, w_px, h_px) fitting the header box, or None."""
    if not logo_b64:
        return None
    try:
        raw = base64.b64decode(logo_b64)
        from PIL import Image
        with Image.open(io.BytesIO(raw)) as img:
            w, h = img.size
            if img.format not in ('PNG', 'JPEG', 'GIF', 'BMP'):
                buf = io.BytesIO()
                img.convert('RGBA').save(buf, 'PNG')
                raw = buf.getvalue()
        scale = min(max_w / w, max_h / h, 1.0)
        return io.BytesIO(raw), scale, scale, w * scale, h * scale
    except Exception:
        return None


def build_workbook(company, rows, filters=None, generated_by='', template=False):
    """
    :param company: dict(name, address, contact, logo(b64), currency)
    :param rows: list of dict(voucher, date, classification, description, vendor,
                 fiscal_status, wht_label, gross, wht_rate)
    :param filters: dict used for the sub-title line
    :param template: True -> header + empty formatted table only
    :return: xlsx bytes
    """
    cur = company.get('currency') or 'IDR'
    out = io.BytesIO()
    wb = xlsxwriter.Workbook(out, {'in_memory': True})
    ws = wb.add_worksheet('Expenses Ledger')
    ws.hide_gridlines(2)

    base = {'font_name': 'Calibri', 'font_size': 10, 'valign': 'vcenter'}

    def fmt(**kw):
        d = dict(base)
        d.update(kw)
        return wb.add_format(d)

    f_name = fmt(font_size=18, bold=True, font_color=NAVY, valign='bottom')
    f_addr = fmt(font_size=9, font_color=GREY_TEXT, text_wrap=True, valign='top')
    f_contact = fmt(font_size=9, font_color=GREY_TEXT, valign='top')
    f_title = fmt(font_size=13, bold=True, font_color=NAVY, bottom=2, bottom_color=NAVY)
    f_filter = fmt(font_size=9, italic=True, font_color=GREY_TEXT, text_wrap=True)
    f_head = fmt(bold=True, font_color='#FFFFFF', bg_color=NAVY, align='center',
                 text_wrap=True, border=1, border_color=BORDER)

    def body(zebra, **kw):
        d = dict(border=1, border_color=BORDER)
        if zebra:
            d['bg_color'] = ZEBRA
        d.update(kw)
        return fmt(**d)

    styles = {}
    for z in (False, True):
        styles[z] = {
            'center': body(z, align='center'),
            'left': body(z, align='left', text_wrap=True),
            'date': body(z, align='center', num_format='dd-mmm-yyyy'),
            'amount': body(z, align='right', num_format=MONEY),
            'pct': body(z, align='right', num_format='0.0%'),
        }
    f_total_l = fmt(bold=True, bg_color=TOTAL_BG, top=6, bottom=1, border_color=NAVY)
    f_total_n = fmt(bold=True, bg_color=TOTAL_BG, top=6, bottom=1, border_color=NAVY,
                    align='right', num_format=MONEY)

    # --- column widths ---------------------------------------------------
    ws.set_column(0, 0, 3)
    for i, w in enumerate(WIDTHS):
        ws.set_column(i + 1, i + 1, w)

    # --- company header: logo (col B) | name + address aligned (col C on) -
    ws.set_row(1, 30)
    ws.set_row(2, 26)
    ws.set_row(3, 16)
    last_col = len(WIDTHS)  # column L
    ws.merge_range(1, 2, 1, last_col, company.get('name', ''), f_name)
    ws.merge_range(2, 2, 2, last_col, company.get('address', ''), f_addr)
    ws.merge_range(3, 2, 3, last_col, company.get('contact', ''), f_contact)

    logo = _logo_image(company.get('logo'))
    if logo:
        stream, xs, ys, w_px, h_px = logo
        box_h = (30 + 26 + 16) / 0.75        # rows 2-4 in pixels
        box_w = WIDTHS[0] * 7 + 5            # column B in pixels
        ws.insert_image(1, 1, 'logo.png', {
            'image_data': stream, 'x_scale': xs, 'y_scale': ys,
            'x_offset': max((box_w - w_px) / 2, 2),
            'y_offset': max((box_h - h_px) / 2, 2),
            'object_position': 2,
        })

    # --- title + filters ---------------------------------------------------
    ws.set_row(4, 24)
    ws.merge_range(4, 1, 4, last_col,
                   'REPORT: OPERATIONAL EXPENSES & WITHHOLDING TAX (PPH) LEDGER', f_title)

    if template:
        sub = ('Blank template - enter vouchers below; WHT Deducted and Net Paid '
               'calculate automatically.')
    else:
        f = filters or {}

        def fm(d):
            return d.strftime('%d-%b-%Y') if isinstance(d, (date, datetime)) else str(d or '')
        sub = ('Period: %s to %s  |  Companies: %s  |  Cost Classification: %s  |  '
               'Employee: %s  |  Job No.: %s  |  Created By: %s'
               % (fm(f.get('date_from')), fm(f.get('date_to')), f.get('companies', ''),
                  f.get('classification', 'All'), f.get('employee', 'All'),
                  f.get('job', 'All'), f.get('created_by', 'All')))
    ws.set_row(5, 28)
    ws.merge_range(5, 1, 5, last_col, sub, f_filter)

    # --- table header --------------------------------------------------------
    ws.set_row(HEADER_ROW, 30)
    for i, h in enumerate(HEADERS):
        ws.write(HEADER_ROW, i + 1, h.format(cur=cur), f_head)

    # --- body -----------------------------------------------------------------
    data = [None] * TEMPLATE_ROWS if template else rows
    totals = [0.0, 0.0]
    for n, r in enumerate(data):
        row = FIRST_DATA_ROW + n
        xl = row + 1
        s = styles[n % 2 == 1]
        ws.set_row(row, 20)
        if r is None:
            for c, key in zip(range(1, 8),
                              ['center', 'date', 'left', 'left', 'left', 'center', 'center']):
                ws.write_blank(row, c, None, s[key])
            ws.write_blank(row, 8, None, s['amount'])
            ws.write_blank(row, 9, None, s['pct'])
        else:
            ws.write(row, 1, r['voucher'], s['center'])
            d = r.get('date')
            if d:
                if not isinstance(d, datetime):
                    d = datetime.combine(d, datetime.min.time())
                ws.write_datetime(row, 2, d, s['date'])
            else:
                ws.write_blank(row, 2, None, s['date'])
            ws.write(row, 3, r['classification'], s['left'])
            ws.write(row, 4, r['description'], s['left'])
            ws.write(row, 5, r['vendor'], s['left'])
            ws.write(row, 6, r['fiscal_status'], s['center'])
            ws.write(row, 7, r['wht_label'], s['center'])
            ws.write_number(row, 8, r['gross'] or 0.0, s['amount'])
            ws.write_number(row, 9, r['wht_rate'] or 0.0, s['pct'])
        gross = (r or {}).get('gross') or 0.0
        wht = gross * ((r or {}).get('wht_rate') or 0.0)
        totals[0] += gross
        totals[1] += wht
        ws.write_formula(row, 10, '=I%d*J%d' % (xl, xl), s['amount'], wht)
        ws.write_formula(row, 11, '=I%d-K%d' % (xl, xl), s['amount'], gross - wht)

    first_xl = FIRST_DATA_ROW + 1
    last_xl = FIRST_DATA_ROW + len(data)
    tr = FIRST_DATA_ROW + len(data)
    ws.set_row(tr, 22)
    ws.merge_range(tr, 1, tr, 7, 'TOTAL EXPENSES', f_total_l)
    ws.write_blank(tr, 9, None, f_total_l)
    for col, letter, val in ((8, 'I', totals[0]), (10, 'K', totals[1]),
                             (11, 'L', totals[0] - totals[1])):
        ws.write_formula(tr, col, '=SUM(%s%d:%s%d)' % (letter, first_xl, letter, last_xl),
                         f_total_n, val)

    if not template and generated_by:
        f_foot = fmt(font_size=8, italic=True, font_color=GREY_TEXT)
        ws.write(tr + 2, 1, 'Generated by %s on %s'
                 % (generated_by, datetime.now().strftime('%d-%b-%Y %H:%M')), f_foot)

    # --- sheet settings -----------------------------------------------------
    ws.freeze_panes(FIRST_DATA_ROW, 0)
    if not template:
        ws.autofilter(HEADER_ROW, 1, tr - 1, last_col)
    ws.set_landscape()
    ws.set_paper(9)
    ws.fit_to_pages(1, 0)
    ws.repeat_rows(HEADER_ROW)
    ws.print_area(0, 0, tr + 2, last_col)
    ws.set_footer('&LPage &P of &N&R&D')
    wb.close()
    return out.getvalue()

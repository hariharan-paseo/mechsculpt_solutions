# -*- coding: utf-8 -*-
"""Pure-python Excel builder (no Odoo import) for the Expense Purchase Report.

Layout of every register sheet (Purchase / Expense):
    rows 1-3  company logo, name, address, contact
    row 4     report title band
    row 5     applied filters
    row 7     column headers (auto-filter, frozen)
    row 8..   data; TOTAL AMOUNT is a live formula (= INVOICE AMT + GST AMT)
    last      totals with SUBTOTAL() so they follow the auto-filter

The Summary sheet only holds SUMIFS() formulas that read the register sheets,
so any edit in a register sheet flows into the summary.
"""
import base64
import io

import xlsxwriter
from xlsxwriter.utility import xl_col_to_name, xl_rowcol_to_cell

# ---------------------------------------------------------------- palette
# MechSculpt brand colours, light / print-friendly layout:
# navy text and rules, pale-blue table headers, orange only as an accent.
PRIMARY = '#2B4C7E'        # navy - company name, titles, header text, totals text
NAVY_DARK = '#1F3A63'      # table header text
HEAD_BG = '#DCE4F0'        # pale blue - table header row
ORANGE = '#EE8640'         # accent - totals rule, filter label marker, summary tab
STEEL = '#6D6E71'          # grey - secondary text
ACCENT = '#FFFFFF'         # totals rows stay white (low ink)
GREY_TEXT = STEEL
BORDER = '#D5D9E0'
ZEBRA = '#F7F8FA'
NON_GST_TEXT = '#8A8A8A'

UNCATEGORISED = 'Uncategorised'
MONEY = '#,##0.00;[Red]-#,##0.00;"-"'
DATE_FMT = 'dd-mmm-yyyy'
PCT = '0%;-0%;"-"'          # whole rate, e.g. 9%
PCT_DEC = '0.0#%;-0.0#%;"-"'  # fractional rate, e.g. 8.25%


def _pct_format(rate):
    """rate in percent (9.0) -> number format that shows it cleanly."""
    return PCT if float(rate or 0).is_integer() else PCT_DEC


def _gst_rate(rows, company):
    """The company's single GST rate (percent)."""
    rate = company.get('gst_rate') or 0.0
    if not rate:
        rate = max([r.get('gst_rate') or 0.0 for r in rows] or [0.0])
    return rate

# key, header, width
COLUMNS = [
    ('sno', 'SNO', 7),
    ('category', 'EXPENSE CATEGORY', 24),
    ('quarter', 'GST FILING', 11),
    ('gst_status', 'GST Status', 11),
    ('buyer', 'Purchase Person', 18),
    ('date', 'DATE', 13),
    ('invoice_no', 'INVOICE NO', 20),
    ('supplier', 'NAME OF THE SUPPLIER', 34),
    ('description', 'DESCRIPTION', 40),
    ('reg_no', 'REGISTRATION NO', 16),
    ('untaxed', 'INVOICE AMT', 15),
    ('gst_pct', 'GST %', 9),
    ('tax', 'GST AMT', 14),
    ('total', 'TOTAL AMOUNT({sym})', 17),
]
# Extra column (after SNO) on the combined "Purchase & Expense" sheet.
TYPE_COLUMN = ('type', 'TYPE', 11)


def _columns(show_type=False):
    """Return (columns, {key: index}) for a register sheet."""
    cols = list(COLUMNS)
    if show_type:
        cols.insert(1, TYPE_COLUMN)
    return cols, {key: idx for idx, (key, _h, _w) in enumerate(cols)}

HEADER_ROW = 8            # 0-based -> Excel row 9
FIRST_DATA_ROW = 9        # 0-based -> Excel row 10


def _logo_image(logo_b64, max_w=120, max_h=64):
    """Return (stream, scale) fitting the header box, or None."""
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
        scale = min(max_w / float(w), max_h / float(h), 1.0)
        return io.BytesIO(raw), scale
    except Exception:  # noqa: BLE001 - a broken logo must never block the report
        return None


class _Formats:
    def __init__(self, wb):
        self.wb = wb
        self.base = {'font_name': 'Calibri', 'font_size': 10, 'valign': 'vcenter'}
        self._cache = {}
        f = self.get
        self.name = f(font_size=18, bold=True, font_color=PRIMARY, valign='bottom',
                      align='center')
        self.addr = f(font_size=9, font_color=GREY_TEXT, text_wrap=True, valign='top',
                      align='center')
        self.contact = f(font_size=9, font_color=GREY_TEXT, valign='top', align='center')
        self.title = f(font_size=14, bold=True, font_color=PRIMARY,
                       bottom=2, bottom_color=PRIMARY)
        self.period = f(font_size=11, bold=True, font_color=PRIMARY, align='right',
                        bottom=2, bottom_color=PRIMARY)
        self.f_label = f(font_size=9, bold=True, font_color=PRIMARY, bg_color=ZEBRA,
                         indent=1, top=1, bottom=1, top_color=BORDER, bottom_color=BORDER,
                         left=4, left_color=ORANGE)
        self.f_value = f(font_size=9, font_color='#222222', text_wrap=True, indent=1,
                         top=1, bottom=1, right=1, top_color=BORDER,
                         bottom_color=BORDER, right_color=BORDER)
        self.filters = f(font_size=9, italic=True, font_color=GREY_TEXT, text_wrap=True,
                         valign='top')
        self.head = f(bold=True, font_color=NAVY_DARK, bg_color=HEAD_BG, align='center',
                      text_wrap=True, border=1, border_color=BORDER)
        self.head_left = f(bold=True, font_color=NAVY_DARK, bg_color=HEAD_BG, align='left',
                           text_wrap=True, border=1, border_color=BORDER, indent=1)
        self.band = f(font_size=12, bold=True, font_color=PRIMARY, bg_color=HEAD_BG,
                      align='center', top=2, top_color=ORANGE, bottom=1,
                      bottom_color=PRIMARY)
        self.sub = f(font_size=9, italic=True, bold=True, font_color=STEEL)
        self.section = f(font_size=12, bold=True, font_color=PRIMARY, bottom=2,
                         bottom_color=PRIMARY)
        self.note = f(font_size=9, italic=True, font_color=GREY_TEXT)
        self.empty = f(italic=True, font_color=GREY_TEXT, align='center', border=1,
                       border_color=BORDER)
        self.zebra = f(bg_color=ZEBRA)
        self.non_gst = f(font_color=NON_GST_TEXT)
        self.gst = f(font_color=PRIMARY, bold=True)

    def get(self, **kw):
        key = tuple(sorted(kw.items()))
        if key not in self._cache:
            d = dict(self.base)
            d.update(kw)
            self._cache[key] = self.wb.add_format(d)
        return self._cache[key]

    def cell(self, **kw):
        d = {'border': 1, 'border_color': BORDER}
        d.update(kw)
        return self.get(**d)

    def total(self, **kw):
        d = {'bold': True, 'bg_color': ACCENT, 'font_color': PRIMARY,
             'top': 2, 'top_color': ORANGE, 'bottom': 1, 'bottom_color': PRIMARY, 'left': 1, 'right': 1,
             'left_color': BORDER, 'right_color': BORDER}
        d.update(kw)
        return self.get(**d)


def _write_header(ws, fm, company, title, info, last_col):
    """Company block, title band (title left / period right) and a filter grid.

    :param info: dict(period=str, items=[(label, value), ...]) - items are laid
        out three per row as label / value boxes.
    """
    ws.set_row(0, 30)
    ws.set_row(1, 26)
    ws.set_row(2, 16)
    ws.set_row(3, 28)
    ws.set_row(4, 6)
    ws.set_row(7, 8)

    logo = _logo_image(company.get('logo'))
    # Company text is centred across the full sheet width; the logo floats
    # over the top-left cells.
    text_col = 0
    if logo:
        stream, scale = logo
        ws.insert_image(0, 0, 'logo.png', {
            'image_data': stream, 'x_scale': scale, 'y_scale': scale,
            'x_offset': 4, 'y_offset': 4, 'object_position': 3})
    ws.merge_range(0, text_col, 0, last_col, company.get('name') or '', fm.name)
    ws.merge_range(1, text_col, 1, last_col, company.get('address') or '', fm.addr)
    ws.merge_range(2, text_col, 2, last_col, company.get('contact') or '', fm.contact)

    # Title band: report name on the left, period on the right.
    mid = last_col // 2
    ws.merge_range(3, 0, 3, mid, title.upper(), fm.title)
    ws.merge_range(3, mid + 1, 3, last_col, info.get('period') or '', fm.period)

    # Filter grid: 2 rows x 3 (label | value) boxes.
    n_cols = last_col + 1
    pair_w = n_cols // 3
    label_w = max(1, pair_w // 2)
    items = list(info.get('items') or [])
    for r in range(2):
        row = 5 + r
        ws.set_row(row, 22)
        for p in range(3):
            idx = r * 3 + p
            label, value = items[idx] if idx < len(items) else ('', '')
            c0 = p * pair_w
            c_label_end = c0 + label_w - 1
            c_end = last_col if p == 2 else c0 + pair_w - 1
            _merge(ws, row, c0, c_label_end, label, fm.f_label)
            _merge(ws, row, c_label_end + 1, c_end, value, fm.f_value)


def _merge(ws, row, c1, c2, value, fmt):
    if c2 > c1:
        ws.merge_range(row, c1, row, c2, value, fmt)
    else:
        ws.write(row, c1, value, fmt)


def _write_register(wb, fm, section, company, filters_text, cur):
    """One register sheet. Returns dict with the data range info for the summary."""
    ws = wb.add_worksheet(section['sheet'])
    COLS, COL = _columns(section.get('show_type'))
    LAST_COL = len(COLS) - 1
    ws.hide_gridlines(2)
    ws.set_zoom(90)
    ws.set_tab_color(PRIMARY)  # register tabs: navy
    for idx, (_k, _h, width) in enumerate(COLS):
        ws.set_column(idx, idx, width)

    _write_header(ws, fm, company, section['title'], filters_text, LAST_COL)

    ws.set_row(HEADER_ROW, 32)
    for idx, (_k, header, _w) in enumerate(COLS):
        ws.write(HEADER_ROW, idx, header.format(sym=company.get('symbol') or cur), fm.head)

    rows = section['rows']
    f_text = fm.cell()
    f_wrap = fm.cell(text_wrap=True)
    f_center = fm.cell(align='center')
    f_date = fm.cell(num_format=DATE_FMT, align='center')
    f_money = fm.cell(num_format=MONEY)
    f_total_cell = fm.cell(num_format=MONEY, bold=True)

    c_unt = xl_col_to_name(COL['untaxed'])
    c_tax = xl_col_to_name(COL['tax'])

    if not rows:
        ws.merge_range(FIRST_DATA_ROW, 0, FIRST_DATA_ROW, LAST_COL,
                       'No records found for the selected filters.', fm.empty)
        last_data_row = FIRST_DATA_ROW
    else:
        for i, r in enumerate(rows):
            row = FIRST_DATA_ROW + i
            excel_row = row + 1
            ws.write_number(row, COL['sno'], i + 1, f_center)
            if 'type' in COL:
                ws.write(row, COL['type'], r.get('type') or '', f_center)
            ws.write(row, COL['category'], r.get('category') or UNCATEGORISED, f_text)
            ws.write(row, COL['quarter'], r.get('quarter') or '', f_center)
            ws.write(row, COL['gst_status'], r.get('gst_status') or '', f_center)
            ws.write(row, COL['buyer'], r.get('buyer') or '', f_text)
            if r.get('date'):
                ws.write_datetime(row, COL['date'], r['date'], f_date)
            else:
                ws.write_blank(row, COL['date'], None, f_date)
            ws.write_string(row, COL['invoice_no'], r.get('invoice_no') or '', f_text)
            ws.write(row, COL['supplier'], r.get('supplier') or '', f_wrap)
            ws.write(row, COL['description'], r.get('description') or '', f_wrap)
            ws.write_string(row, COL['reg_no'], r.get('reg_no') or '', f_center)
            untaxed = round(r.get('untaxed') or 0.0, 2)
            tax = round(r.get('tax') or 0.0, 2)
            ws.write_number(row, COL['untaxed'], untaxed, f_money)
            ws.write_number(row, COL['tax'], tax, f_money)
            # GST % = rate of the GST tax on the document (0 for non-GST).
            rate = r.get('gst_rate') or 0.0
            ws.write_number(row, COL['gst_pct'], rate / 100.0,
                            fm.cell(num_format=_pct_format(rate), align='center'))
            # Live formula: edits in INVOICE AMT / GST AMT update the total.
            ws.write_formula(row, COL['total'],
                             '=%s%d+%s%d' % (c_unt, excel_row, c_tax, excel_row),
                             f_total_cell, round(untaxed + tax, 2))
        last_data_row = FIRST_DATA_ROW + len(rows) - 1

        # Zebra + GST highlight as conditional formats: they survive sort/filter.
        rng = (FIRST_DATA_ROW, 0, last_data_row, LAST_COL)
        ws.conditional_format(*rng, {'type': 'formula', 'criteria': '=MOD(ROW(),2)=0',
                                     'format': fm.zebra})
        gst_col = COL['gst_status']
        ws.conditional_format(FIRST_DATA_ROW, gst_col, last_data_row, gst_col, {
            'type': 'cell', 'criteria': '==', 'value': '"NON GST"', 'format': fm.non_gst})
        ws.conditional_format(FIRST_DATA_ROW, gst_col, last_data_row, gst_col, {
            'type': 'cell', 'criteria': '==', 'value': '"GST"', 'format': fm.gst})
        ws.autofilter(HEADER_ROW, 0, last_data_row, LAST_COL)

    # Totals row: SUBTOTAL(109, ...) ignores rows hidden by the auto-filter.
    total_row = last_data_row + 2
    ws.set_row(total_row, 22)
    ws.merge_range(total_row, 0, total_row, COL['untaxed'] - 1,
                   'TOTAL (follows the filter)', fm.total(align='right'))
    for key in ('untaxed', 'tax', 'total'):
        col = COL[key]
        rng = '%s:%s' % (xl_rowcol_to_cell(FIRST_DATA_ROW, col),
                         xl_rowcol_to_cell(last_data_row, col))
        value = round(sum((r.get('untaxed') or 0.0) + (r.get('tax') or 0.0) if key == 'total'
                          else (r.get(key) or 0.0) for r in rows), 2)
        ws.write_formula(total_row, col, '=SUBTOTAL(109,%s)' % rng,
                         fm.total(num_format=MONEY), value)
    # Company GST rate, shown when the visible rows carry GST.
    rate = _gst_rate(rows, company)
    t_tax = xl_rowcol_to_cell(total_row, COL['tax'])
    ws.write_formula(total_row, COL['gst_pct'],
                     '=IF(%s=0,0,%s)' % (t_tax, rate / 100.0),
                     fm.total(num_format=_pct_format(rate), align='center'),
                     rate / 100.0 if any(r.get('tax') for r in rows) else 0)
    ws.write(total_row + 1, 0,
             'Tip: use the filter arrows in the header row; totals recalculate for the visible rows.',
             fm.note)

    ws.freeze_panes(FIRST_DATA_ROW, 2)
    ws.repeat_rows(HEADER_ROW)
    ws.set_landscape()
    ws.set_paper(9)  # A4
    ws.fit_to_pages(1, 0)
    ws.set_margins(left=0.3, right=0.3, top=0.5, bottom=0.6)
    ws.set_footer('&L&8%s  |  %s&R&8Page &P of &N' % (
        section['title'].replace('&', '&&'), (filters_text.get('period') or '').replace('&', '&&')))

    return {
        'sheet': section['sheet'],
        'label': section['label'],
        'first': FIRST_DATA_ROW + 1,
        'last': last_data_row + 1,
        'has_rows': bool(rows),
        'col': COL,
    }


def _sumifs(info, sum_key, criteria):
    """SUMIFS on one register sheet. criteria: list of (column key, criteria expr)."""
    if not info['has_rows']:
        return '0'

    def rng(key):
        col = xl_col_to_name(info['col'][key])
        return "'%s'!$%s$%d:$%s$%d" % (info['sheet'], col, info['first'], col, info['last'])

    parts = [rng(sum_key)]
    for key, expr in criteria:
        parts += [rng(key), expr]
    return 'SUMIFS(%s)' % ','.join(parts)


def _cat(r):
    return r.get('category') or UNCATEGORISED


def _total_amt(r):
    return (r.get('untaxed') or 0.0) + (r.get('tax') or 0.0)


def _pre_sum(rows, pred, amount=_total_amt):
    return round(sum(amount(r) for r in rows if pred(r)), 2)


AMOUNT_KEYS = ('untaxed', 'tax', 'total')


def _amount_getter(key):
    if key == 'total':
        return _total_amt
    return lambda r: r.get(key) or 0.0


# Summary table layout: label | INVOICE AMT | GST % | GST AMT | TOTAL
PIVOT_OFFSETS = {'untaxed': 1, 'gst_pct': 2, 'tax': 3, 'total': 4}
PIVOT_WIDTH = 5


def _pivot(ws, fm, row, col, first_header, labels, crit_key, info, rows, cur, sym,
           company):
    """Pivot-style table: one line per label with Invoice / GST % / GST / Total
    (SUMIFS on the register sheet) and a Total Result line.
    Returns the last row used."""
    f_label = fm.cell(indent=1)
    f_money = fm.cell(num_format=MONEY)
    f_money_b = fm.cell(num_format=MONEY, bold=True)
    rate = _gst_rate(rows, company)
    f_pct = fm.cell(num_format=_pct_format(rate), align='center')
    heads = [first_header, 'INVOICE AMT', 'GST %', 'GST AMT', 'TOTAL AMOUNT(%s)' % sym]
    c_unt = col + PIVOT_OFFSETS['untaxed']
    c_pct = col + PIVOT_OFFSETS['gst_pct']
    c_tax = col + PIVOT_OFFSETS['tax']

    def pct_formula(r_):
        # One GST rate per company: show it where the line carries GST.
        t = xl_rowcol_to_cell(r_, c_tax)
        return '=IF(%s=0,0,%s)' % (t, rate / 100.0)

    def pct_cached(rs):
        return rate / 100.0 if any(r.get('tax') for r in rs) else 0

    def key_of(r):
        return _cat(r) if crit_key == 'category' else r.get(crit_key)

    ws.set_row(row, 24)
    for i, h in enumerate(heads):
        ws.write(row, col + i, h, fm.head_left if i == 0 else fm.head)
    first = row + 1
    for n, label in enumerate(labels):
        r_ = first + n
        ws.write(r_, col, label, f_label)
        crit = '"%s"' % label.replace('"', '""')
        match = [r for r in rows if key_of(r) == label]
        for key in AMOUNT_KEYS:
            ws.write_formula(r_, col + PIVOT_OFFSETS[key],
                             '=' + _sumifs(info, key, [(crit_key, crit)]),
                             f_money_b if key == 'total' else f_money,
                             _pre_sum(match, lambda r: True, _amount_getter(key)))
        ws.write_formula(r_, c_pct, pct_formula(r_), f_pct, pct_cached(match))
    last = first + len(labels) - 1
    tot = last + 1
    in_table = [r for r in rows if key_of(r) in labels]
    ws.write(tot, col, 'Total Result', fm.total(indent=1))
    for key in AMOUNT_KEYS:
        c = col + PIVOT_OFFSETS[key]
        ws.write_formula(tot, c, '=SUM(%s:%s)' % (
            xl_rowcol_to_cell(first, c), xl_rowcol_to_cell(last, c)),
            fm.total(num_format=MONEY),
            _pre_sum(in_table, lambda r: True, _amount_getter(key)))
    ws.write_formula(tot, c_pct, pct_formula(tot),
                     fm.total(num_format=_pct_format(rate), align='center'),
                     pct_cached(in_table))
    if labels:
        ws.conditional_format(first, col, last, col + PIVOT_WIDTH - 1, {
            'type': 'formula', 'criteria': '=MOD(ROW(),2)=0', 'format': fm.zebra})
    return tot


def _write_summary(ws, fm, company, title, filters_text, cur, sym, blocks, categories,
                   quarters):
    """blocks: [(label, info, rows)] in display order."""
    ws.hide_gridlines(2)
    ws.set_zoom(90)
    ws.set_tab_color(ORANGE)
    right = PIVOT_WIDTH + 1                 # left table A-E, gap F, right table G-K
    last_col = right + PIVOT_WIDTH - 1
    ws.set_column(0, 0, 30)                 # A  expense category
    ws.set_column(1, PIVOT_WIDTH - 1, 15)   # B-E amounts
    ws.set_column(2, 2, 9)                  # C  GST %
    ws.set_column(PIVOT_WIDTH, PIVOT_WIDTH, 3)   # F gap
    ws.set_column(right, right, 14)         # G  GST filing
    ws.set_column(right + 1, last_col, 15)  # H-K amounts
    ws.set_column(right + 2, right + 2, 9)  # I  GST %

    _write_header(ws, fm, company, title, filters_text, last_col)

    row = 9
    for label, info, rows in blocks:
        ws.set_row(row, 26)
        ws.merge_range(row, 0, row, last_col, '%s SUMMARY' % label.upper(), fm.band)
        row += 2
        ws.write(row - 1, 0, 'By expense category', fm.sub)
        ws.write(row - 1, right, 'By GST filing quarter', fm.sub)
        end_left = _pivot(ws, fm, row, 0, 'EXPENSE CATEGORY', categories, 'category',
                          info, rows, cur, sym, company)
        end_right = _pivot(ws, fm, row, right, 'GST FILING', quarters, 'quarter',
                           info, rows, cur, sym, company)
        row = max(end_left, end_right) + 3

    ws.write(row, 0, 'All figures are formulas linked to the register sheets; '
                     'editing an amount there updates this summary.', fm.note)
    ws.set_landscape()
    ws.set_paper(9)
    ws.fit_to_pages(1, 0)
    ws.activate()


def build_workbook(company, sections, filters_text=None, title='Expense Purchase Report',
                   categories=None, quarters=None):
    """
    :param company: dict(name, address, contact, logo (base64), currency)
    :param sections: list of dict(sheet, label, title, rows, show_type); rows are
        dicts with type (Purchase / Expense, used when show_type), category, quarter, gst_status, buyer, date, invoice_no, supplier,
        description, reg_no, untaxed, tax
    :return: xlsx bytes
    """
    cur = company.get('currency') or ''
    filters_text = filters_text or {}
    out = io.BytesIO()
    wb = xlsxwriter.Workbook(out, {'in_memory': True, 'remove_timezone': True})
    wb.set_properties({'title': title, 'company': company.get('name') or '',
                       'comments': 'Generated by Odoo'})
    fm = _Formats(wb)

    # Every category passed in is listed in the summary (zero or not), plus any
    # category that only shows up in the data.
    row_cats = {_cat(r) for sec in sections for r in sec['rows']}
    categories = list(categories or [])
    extra = sorted((c for c in row_cats if c not in categories and c != UNCATEGORISED),
                   key=str.lower)
    categories += extra
    if UNCATEGORISED in row_cats and UNCATEGORISED not in categories:
        categories.append(UNCATEGORISED)
    if not categories:
        categories = [UNCATEGORISED]

    quarters = list(quarters or [])
    for sec in sections:
        for r in sec['rows']:
            if r.get('quarter') and r['quarter'] not in quarters:
                quarters.append(r['quarter'])
    quarters.sort(key=lambda q: (q[3:], q[:2]))  # "Q1" or "Q1-2026"

    # The summary is the first tab; its formulas reference register sheets
    # that are created afterwards, which is fine for Excel / LibreOffice.
    summary_ws = wb.add_worksheet('Summary')
    blocks, combined = [], None
    for section in sections:
        info = _write_register(wb, fm, section, company, filters_text, cur)
        if section.get('show_type'):
            combined = (section['label'], info, section['rows'])
        else:
            blocks.append((section['label'], info, section['rows']))
    if combined:
        blocks.append(combined)   # Purchase, Expense, then Purchase & Expense

    _write_summary(summary_ws, fm, company, title, filters_text, cur,
                   company.get('symbol') or cur, blocks, categories, quarters)
    wb.close()
    return out.getvalue()


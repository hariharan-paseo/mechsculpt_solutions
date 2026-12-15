"""Excel builder (no Odoo dependency) for the Sale & Expense report - headers only."""
import io

import xlsxwriter

from .xlsx_builder import _logo_image

NAVY = '#1F497D'
GREY_TEXT = '#595959'
BORDER = '#D9D9D9'
LOGO_COL_WIDTH = 14

# # (sheet name, report title, column widths (from column B), column headers)
# SHEETS = [
#     ('Tax & Financial Summary',
#      'REPORT: {year} CORPORATE TAX & BATAM FTZ FINANCIAL SUMMARY (SPT TAHUNAN PPH BADAN)',
#      [LOGO_COL_WIDTH, 56, 24, 24, 24, 46],
#      ['Line', 'Financial & Fiscal Statement Line Item', 'Commercial ({cur})',
#       'Fiscal Adjustment (+/-)', 'Taxable Base ({cur})', 'Batam FTZ Regulatory Reference']),
#     ('Sales Ledger',
#      'REPORT: {year} SALES & OUTGOING REQUISITION INVOICES',
#      [LOGO_COL_WIDTH, 17, 13, 35, 20, 18, 28, 46, 10, 20, 18, 22, 12, 20],
#      ['No', 'Invoice No.', 'Invoice Date', 'Customer / Bill To', 'Destination',
#       'Project Name', 'FTZ Tax Status', 'Description / Subject', 'Currency',
#       'Invoice Amount (Orig)', 'Exchange Rate ({cur})', 'Total Sales ({cur})',
#       'VAT Rate', 'VAT Collected ({cur})']),
#     ('Expenses Ledger',
#      'REPORT: {year} COST OF GOODS SOLD (COGS) & OPERATING EXPENSES LEDGER',
#      [LOGO_COL_WIDTH + 1, 13, 28, 45, 30, 16, 22, 20, 12, 18, 20],
#      ['Voucher No.', 'Date', 'Cost Classification', 'Expense Description',
#       'Vendor / Beneficiary', 'Fiscal Status', 'Withholding Tax (PPh)',
#       'Gross Amount ({cur})', 'WHT Rate', 'WHT Deducted ({cur})', 'Net Paid ({cur})']),
#     ('WHT e-Bupot Summary',
#      'REPORT: WITHHOLDING TAX (E-BUPOT UNIFIKASI) MONTHLY FILING SUMMARY',
#      [LOGO_COL_WIDTH, 46, 20, 24, 24, 25, 30],
#      ['Tax Type', 'Object / Transaction Type', 'Rate', 'Gross Base ({cur})',
#       'Tax Withheld ({cur})', 'Filing System', 'Remittance & Filing Due Date']),
# ]

SHEETS = [
    ('Sales Ledger',
     'REPORT: {year} SALES & OUTGOING REQUISITION INVOICES',
     [LOGO_COL_WIDTH, 17, 13, 35, 20, 18, 28, 46, 10, 20, 18, 22, 12, 20],
     ['No', 'Invoice No.', 'Invoice Date', 'Customer / Bill To', 'Destination',
      'Project Name', 'FTZ Tax Status', 'Description / Subject', 'Currency',
      'Invoice Amount (Orig)', 'Exchange Rate ({cur})', 'Total Sales ({cur})',
      'VAT Rate', 'VAT Collected ({cur})']),
]


def build_sale_expense_workbook(company, filters):
    """
    :param company: dict(name, address, contact, logo(b64), currency)
    :param filters: dict(date_from, date_to, customer, currency)  (display only)
    :return: xlsx bytes
    """
    cur = filters.get('currency') or company.get('currency') or 'IDR'
    d1, d2 = filters.get('date_from'), filters.get('date_to')
    year = d1.year if d1 else ''
    if d1 and d2 and d1.year != d2.year:
        year = '%s-%s' % (d1.year, d2.year)
    sub = 'Period: %s to %s  |  Customer: %s  |  Currency: %s' % (
        d1.strftime('%d-%b-%Y') if d1 else '', d2.strftime('%d-%b-%Y') if d2 else '',
        filters.get('customer') or 'All', cur)

    out = io.BytesIO()
    wb = xlsxwriter.Workbook(out, {'in_memory': True})
    base = {'font_name': 'Calibri', 'font_size': 10, 'valign': 'vcenter'}

    def fmt(**kw):
        d = dict(base)
        d.update(kw)
        return wb.add_format(d)

    f_name = fmt(font_size=18, bold=True, font_color=NAVY, valign='bottom')
    f_addr = fmt(font_size=9, font_color=GREY_TEXT, text_wrap=True, valign='top')
    f_contact = fmt(font_size=9, font_color=GREY_TEXT, valign='top')
    f_title = fmt(font_size=13, bold=True, font_color=NAVY, bottom=2, bottom_color=NAVY)
    f_sub = fmt(font_size=9, italic=True, font_color=GREY_TEXT)
    f_head = fmt(bold=True, font_color='#FFFFFF', bg_color=NAVY, align='center',
                 text_wrap=True, border=1, border_color=BORDER)

    for name, title, widths, headers in SHEETS:
        ws = wb.add_worksheet(name)
        ws.hide_gridlines(2)
        ws.set_column(0, 0, 3)
        for i, w in enumerate(widths):
            ws.set_column(i + 1, i + 1, w)
        last = len(widths)

        # company header: logo in column B, name + address aligned from column C
        ws.set_row(1, 30)
        ws.set_row(2, 26)
        ws.set_row(3, 16)
        ws.merge_range(1, 2, 1, last, company.get('name', ''), f_name)
        ws.merge_range(2, 2, 2, last, company.get('address', ''), f_addr)
        ws.merge_range(3, 2, 3, last, company.get('contact', ''), f_contact)
        logo = _logo_image(company.get('logo'), max_w=LOGO_COL_WIDTH * 7 - 8, max_h=72)
        if logo:
            stream, xs, ys, w_px, h_px = logo
            box_h = (30 + 26 + 16) / 0.75
            box_w = widths[0] * 7 + 5
            ws.insert_image(1, 1, 'logo.png', {
                'image_data': stream, 'x_scale': xs, 'y_scale': ys,
                'x_offset': max((box_w - w_px) / 2, 2),
                'y_offset': max((box_h - h_px) / 2, 2), 'object_position': 2})

        ws.set_row(4, 24)
        ws.merge_range(4, 1, 4, last, title.format(year=year), f_title)
        ws.set_row(5, 18)
        ws.merge_range(5, 1, 5, last, sub, f_sub)

        # column headers only (row 7) - no data rows
        ws.set_row(6, 28)
        for i, h in enumerate(headers):
            ws.write(6, i + 1, h.format(cur=cur), f_head)
        ws.freeze_panes(7, 0)

        EMPTY_ROWS = 20

        # empty formatted rows (values will be filled in future)
        aligns = ['center', 'center', 'center', 'left', 'left', 'left', 'left', 'left',
                  'center', 'right', 'right', 'right', 'right', 'right']
        num_fmts = {9: '#,##0.00', 10: '#,##0', 11: '#,##0', 12: '0.0%', 13: '#,##0'}
        if name == 'Sales Ledger':
            for n in range(EMPTY_ROWS):
                z = n % 2 == 1
                ws.set_row(7 + n, 19)
                for c in range(len(headers)):
                    props = dict(border=1, border_color=BORDER, align=aligns[c])
                    if z:
                        props['bg_color'] = '#F3F6FA'
                    if c in num_fmts:
                        props['num_format'] = num_fmts[c]
                    ws.write_blank(7 + n, c + 1, None, fmt(**props))
        ws.set_landscape()
        ws.set_paper(9)
        ws.fit_to_pages(1, 0)

    wb.close()
    return out.getvalue()
{
    'name': "Sale Order Report - No Page Skip",
    'version': '20.0.0.0.0',
    'summary': "Custom Quotation/Order PDF that avoids the blank-page-skip caused by long order line descriptions",
    'description': """
Adds a second print option, "Quotation / Order (No Page Skip)", on the Sales
Order. It is a copy of the standard sale.report_saleorder_document template
with one change: each order line's description is split line-by-line into
several thin table rows instead of one tall <td>.

Why: wkhtmltopdf (WebKit) treats a single <td>'s content as an unsplittable
block. If a line's description doesn't fit in the remaining space on a page,
wkhtmltopdf pushes the ENTIRE row to the next page, leaving a blank gap.
No page-break CSS property can override this - it's a hardcoded WebKit
table-rendering behaviour, not something author CSS controls.

By rendering each description line as its own (borderless) sub-row, the
biggest "atomic" block wkhtmltopdf can push to the next page is a single
line, not the whole 10+ line description - eliminating the blank-page skip.
""",
    'category': 'Sales/Sales',
    'author': 'Paseo',
    'license': 'LGPL-3',
    'depends': ['sale'],
    'data': [
        'report/report_saleorder_nosplit_template.xml',
        'report/report_action.xml',
    ],
    'installable': True,
    'application': False,
}

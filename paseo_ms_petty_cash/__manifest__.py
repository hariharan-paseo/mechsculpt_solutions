# -*- coding: utf-8 -*-
{
    'name': 'Petty Cash Management',
    'version': '20.0.4.4.1',
    'category': 'Accounting/Petty Cash',
    'sequence': 15,
    'summary': 'Petty cash on standard Odoo objects: cash journals per employee, '
               'Expenses approval, journal entries, live dashboard – all under one menu',
    'description': """
Petty Cash Management (paseo_ms_petty_cash)
===========================================
Built on Odoo standard objects (no parallel accounting):


* Cash Holder      -> account.journal (type Cash, one per employee)
* Send Funds       -> account.move (Dr holder cash / Cr bank or cash journal), single or bulk
* Expense          -> hr.expense paid by company from the holder journal (standard approval)
* Purchase Bill    -> vendor bills of purchase orders (account.move in_invoice) paid from the employee's holder journal
* Cash Return      -> account.move (Dr bank or cash journal / Cr holder cash)
* Holder Transfer  -> two account.move (one per holder journal) via a reconciled transfer account
* Ledger           -> account.move.line with running balance
* Categories       -> expense products (product.product, can_be_expensed)
* Dashboard        -> XML + SCSS only, no custom JavaScript

Every operation is reachable from the single "Petty Cash" main menu.

4.4.1
-----
* Dashboard: the "Owner Account" card is renamed "From Owner Account" and is always shown;
  the separate "Funds sent" card is removed (the returned total moved to the owner card).
* Dashboard: new "Holder Transfers" card showing the net amount moved between holders
  over the period; click it to open those transfer entries.

4.4.0
-----
* Vendor bills: "Paid by Petty Cash" is now a many2many and never mandatory, so a bill can
  record several cash holders (each paying a part) or none at all.
* Petty cash pays confirmed bills only: the "Pay from Petty Cash" button appears once the
  bill is posted, and the wizard no longer confirms draft bills on your behalf.

4.3.0
-----
* New "Company Owner Account" flag on bank/cash journals: marks the owner's own account,
  the one petty cash is sent out from and returned into.  Send Funds and Cash Return
  default to it when no source journal is configured; any journal stays selectable.
* Dashboard: new "Owner Account" card next to "Funds sent", showing the funds sent to the
  holders out of the owner account(s) over the period.  Click it to open those entries.

4.2.0
-----
* Purpose is now a required field everywhere it appears (Send Funds: overall and per-holder).
* Reason is now required on holder-to-holder transfers.
* Send Funds entries record the source bank/cash journal: the holder's notification, the
  Dashboard recent transactions, and the Fund Transfers list all show "Received from Bank/Cash:
  <journal>" so it is clear when the boss/manager transferred money in from the bank.
* Pay Purchase Bills from Petty Cash now supports partial payment: each selected bill gets an
  editable "Amount to Pay" (defaults to the full amount due); reducing it leaves the remainder
  due on the bill (payment_state "Partially Paid").
    """,
    'author': 'Paseo',
    'license': 'LGPL-3',
    'depends': ['hr_expense', 'account', 'purchase', 'hr', 'product', 'mail'],
    'data': [
        'security/petty_cash_security.xml',
        'data/petty_cash_product_data.xml',
        'wizard/petty_cash_holder_wizard_views.xml',
        'wizard/petty_cash_fund_wizard_views.xml',
        'wizard/petty_cash_return_wizard_views.xml',
        'wizard/petty_cash_transfer_wizard_views.xml',
        'wizard/petty_cash_statement_wizard_views.xml',
        'wizard/petty_cash_bill_pay_wizard_views.xml',
        'views/account_journal_views.xml',
        'views/account_move_views.xml',
        'views/account_move_line_views.xml',
        'views/hr_expense_views.xml',
        'views/hr_employee_views.xml',
        'views/petty_cash_dashboard_views.xml',
        'views/res_config_settings_views.xml',
        'report/petty_cash_reports.xml',
        'report/petty_cash_statement_template.xml',
        'views/menus.xml',
        'security/ir.access.csv',
    ],
    'assets': {
        'web.assets_backend': [
            'paseo_ms_petty_cash/static/src/scss/petty_cash.scss',
        ],
    },
    'installable': True,
    'application': True,
}

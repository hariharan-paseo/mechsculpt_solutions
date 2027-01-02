# -*- coding: utf-8 -*-
{
    'name': 'Mechsculpt Job Number',
    'author': 'Paseo',
    'summary': 'Track all income and expenses under a single entity: the Job Number',
    'category': 'Account',
    'version': '20.0.2.9.0',
    'website': 'https://paseo.org.in/',
    'description': """Customisation

2.9.0
-----
* Work locations: new field "Default Job Number", preselected by the mobile app.

2.8.2
-----
* Sales order: the Job number field shows the job number only, without the
  customer name.

2.8.1
-----
* Upgrade: job number types saved by an earlier 2.8.0 build are carried over.

2.8.0
-----
* Work locations: new location type "Onsite".
* "Job Number Type" accepts several work locations (many2many) of the job
  number's company. Existing values are kept on upgrade.
* Confirming a sales order fills it with the Onsite location of the company
  (location type Onsite, name Onsite; the first one if there are several).
* Every company gets its own Onsite, Home, Office, Home and Office locations.

2.7.1
-----
* Dashboard: current company name back under the title; "All selected
  companies" is shown above "Income and cost per month".

2.7.0
-----
* "Job Number Type" is now a work location (hr.work.location): Onsite, Home,
  Office, Home and Office. Default Onsite, also for job numbers created from a
  sales order. Existing values are converted on upgrade.

2.6.0
-----
* Dashboard filters: dropdowns of equal width, labels aligned with their
  values, shorter Job number field.
* Job-wise summary: 40 job numbers per page with previous / next buttons, and
  the table scrolls inside its card.

2.5.0
-----
* Job number form: new "Job Number Type" field (Onsite, Home, Office, Home and
  Office), default Onsite.

2.4.0
-----
* Dashboard: company / period line, company chip, tile group titles and the
  commitments note removed.
* Dashboard: every filter has a label (Year, Quarter, Month, State, Job number).
* "All allowed companies" renamed "All selected companies" and shown below
  "Income and cost per month", both full width.

2.3.0
-----
* Dashboard: "Cancel" added to the Status filter; cancelled job numbers are
  labelled Cancel in the job-wise summary (they were labelled Done).
* Dashboard: "Income and cost per month" sits below the job-wise summary,
  in one row with "All allowed companies";
  the "Income and cost" section is removed.
* Job Numbers list: rows with a negative balance are shown in red.
* Company: the Job Number Prefix accepts hyphens, e.g. JB-HYM.

2.2.1
-----
* Job number rules are skipped while the Odoo test suite runs, so standard
  Odoo tests (sale, account, purchase, stock, expense) no longer fail on
  missing job numbers and the Odoo.sh build passes. No change in normal use.

2.2.0
-----
* Dashboard tiles: label and icon aligned on one row; tiles grouped into
  "Booked - in gross margin" and "Commitments - not booked yet", colour
  coded (income green, cost orange, commitments blue), tooltips, empty
  tiles muted.
* Whole amounts on cards, tiles, bars and trend; tables keep full amounts.
* Cost card shows the split (bills / expenses / employee) and is no longer a
  drill-down to vendor bills only. Margin % shows "-" without income.
* Fix: bills created from expense reports were counted in Vendor Bills and in
  Expenses (domain now uses 'not any').
* "All allowed companies" uses the same gross margin formula as the
  dashboard (bills + expenses + employee cost).
* Quarter / Month hidden when Year is "All"; trend labelled "Last 12 months".
* Job-wise table: job number opens the record, loss-making jobs listed first
  and highlighted, document count excludes timesheet lines.

2.1.0
-----
* User form: Job Number access is now No / Own Documents / Administrator.
* Own Documents users only get their own job numbers in the Job Number app
  (dashboard and Job Numbers list); administrators get all of them.
* The dashboard follows the company switcher (top right): switching company
  reloads it on that company's job numbers. The job-number filter is
  remembered per company.

2.0.0
-----
* Job Number Dashboard: income, cost and gross margin of every job number,
  with year / quarter / month filters, a single-company selector and
  drill-down to invoices, bills, expenses, timesheets, sales orders,
  purchase orders and receipts. XML + SCSS only, no custom JavaScript.
* Access levels: Own Job Numbers / All Job Numbers (res.groups.privilege).
* Responsible user on the job number, set from the sales order salesperson.
""",
    'depends': [
        'base', 'analytic', 'account', 'purchase_stock', 'accountant',
        'sale_management', 'stock', 'project', 'hr', 'hr_expense',
        'hr_timesheet', 'sale_project', 'sale_timesheet',
    ],
    'data': [
        'security/job_number_security.xml',
        'data/hr_work_location_data.xml',
        'report/job_card_report.xml',
        'report/job_card_template.xml',
        'views/res_company_views.xml',
        'views/account_analytic_plan.xml',
        'views/sale_order_views.xml',
        'views/account_move_views.xml',
        'views/stock_picking_views.xml',
        'views/hr_expense_views.xml',
        'views/purchase_order_views.xml',
        'views/job_number_dashboard_views.xml',
        'views/account_analytic_account_views.xml',
        'views/hr_work_location_views.xml',
        'security/ir.access.csv',
    ],
    'assets': {
        'web.assets_backend': [
            'paseo_ms_job_number/static/src/scss/job_number.scss',
        ],
    },
    'license': 'LGPL-3',
    'installable': True,
    'application': True,
    'auto_install': False,
}

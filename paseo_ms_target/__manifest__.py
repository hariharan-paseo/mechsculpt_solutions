{
    'name': 'Paseo Target',
    'version': '20.0.1.17.0',
    'category': 'Sales/CRM',
    'summary': 'Employee basedTarget: leads, won/lost, sales, invoices and expenses (multi-company)',
    'description': """
Paseo Target
===================
* Dashboard menu inside the CRM app (pure Python / XML, no JavaScript):
  CRM Dashboard and Target Dashboard.
* Targets menu in the CRM top bar (before Sales).
* Target Dashboard: monthly / quarterly / yearly view (fiscal year aware),
  at-a-glance summary (achievement ring, plain-language status, time vs
  achievement meter), leaderboard with status filter and forecast,
  top performers, monthly trend and team summary.
* Download the target report as Excel (formulas, charts, filters) or PDF,
  from the dashboard or from Targets > Download Report.
* CRM Dashboard: at-a-glance sales summary, pipeline funnel, sales &
  collection, lost reasons, recent deals; Excel / PDF download.
* Security levels "CRM Target": Own Target / Target Administrator.
* Salesperson is selected as an Employee (hr.employee) instead of a User.
* New "Sales Person (Employee)" field on Leads, Sales Orders and Invoices,
  auto-filled from the user's employee and propagated Lead -> Order -> Invoice.
* KPIs: leads generated, rejected (lost), won, open, quotations, confirmed
  sales, invoices (paid / due) and expenses of the employee.
* RFQ numbers: one sequence per company (RFQ-<prefix>-<yy>-<number>).
* RFQ deadline: creation date + "RFQ Deadline (Days)" (CRM settings, default 7).
  A daily job marks open opportunities past the deadline as lost when they have
  no quotation or every quotation has expired (reason logged in the chatter).
* "Sale Confirmed" on opportunities: at least one sales order is confirmed.
* RFQ approval for the mobile app (20.0.1.15.0): RFQs submitted from the app wait for the
  company's RFQ Approver, who approves or rejects them with a reason (Rejected is not Lost:
  the employee fixes the RFQ and resubmits it). App stage Submitted / Approved / Rejected /
  Lost / Quoted (quotation created) / Sale order (confirmed). A lost RFQ whose deadline is
  extended (or that is restored) is renewed: CRM stage New, RFQ approval Submitted (20.0.1.16.0).
* The RFQ approver is in Cc of the opportunity e-mails; Attachments page on opportunities.
* Multi-company: figures follow the companies selected in the top-right
  company switcher and are converted to the current company currency.
""",
    'author': 'Paseo',
    'license': 'LGPL-3',
    'depends': ['crm', 'sale_crm', 'hr', 'hr_expense', 'account','sale_management'],
    'data': [
        'security/groups.xml',
        'security/ir.access.csv',
        'data/ir_cron_data.xml',
        'data/crm_lost_reason_data.xml',
        'views/hr_employee_views.xml',
        'views/crm_lead_views.xml',
        'views/sale_order_views.xml',
        'views/account_move_views.xml',
        'views/crm_dashboard_views.xml',
        'views/menus.xml',
        'views/sale_employee_target_line_views.xml',
        'views/sale_employee_target_views.xml',
        'views/res_config_settings_views.xml',
        'views/target_dashboard_views.xml',
        'views/target_report_views.xml',
        'report/target_report_templates.xml',
        'views/crm_report_views.xml',
        'report/crm_report_templates.xml',
        'views/sale_employee_target_menus.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'paseo_ms_target/static/src/scss/paseo_crm_dashboard.scss',
            'paseo_ms_target/static/src/scss/paseo_target_dashboard.scss',
        ],
    },
    'post_init_hook': 'post_init_hook',
    'installable': True,
    'application': True,
}

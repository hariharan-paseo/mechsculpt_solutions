# -*- coding: utf-8 -*-
{
    'name': 'Paseo MS HRMS',
    'version': '20.0.1.3.0',
    'category': 'Human Resources',
    'summary': 'Mechsculpt HRMS: employee documents & expiry alerts, contract rules, '
               'overtime capture/approval/payroll, letters',
    'description': """
Paseo MS HRMS (paseo_ms_hrms)
=============================
* Employee master: work permit, medical certificate, flight tickets, experience & education
* Document expiry alerts (default 15 days before) to the employee with configurable CC
* Fixed-term contract length validation per company (e.g. PT Mechsculpt = 3 months)
* Medical leave: supporting document (receipt) mandatory per leave type
* * Company work schedule (shifts with start/end times) generating the working schedule
* Overtime: app capture (start/end), company policy bands,
  monthly list approval, monthly cap, fixed OT modes
* Payslip: OT lines capped monthly, excess OT allocated by payroll, self-only payslip access
* Salary slip in the company (Hymech) format, driven by salary rule / leave type tagging
* Offer letter, experience letter and employment contract reports
* REST endpoints for the mobile app (uses paseo_ms_jwt_auth when installed)
""",
    'author': 'Paseo',
    'license': 'LGPL-3',
    'depends': ['hr', 'hr_holidays', 'hr_payroll', 'mail', 'hr_timesheet'],
    'data': [
        'security/ir.access.csv',
        'data/ir_sequence_data.xml',
        'report/hrms_reports.xml',
        'report/hrms_report_templates.xml',
        'report/hrms_payslip_report.xml',
        'report/hrms_contract_report.xml',
        'views/res_company_views.xml',
        'views/hr_employee_views.xml',
        'views/hrms_payslip_report_views.xml',
        'views/hr_overtime_rate_views.xml',
        'views/hr_overtime_request_views.xml',
        'views/hr_overtime_monthly_views.xml',
        'views/hr_leave_views.xml',
        'views/account_analytic_line_views.xml',
        'wizard/hrms_salary_rule_setup_views.xml',
        'data/mail_template_data.xml',
        'data/ir_cron_data.xml',
        'views/menus.xml',
    ],
    'installable': True,
    'application': True,
}

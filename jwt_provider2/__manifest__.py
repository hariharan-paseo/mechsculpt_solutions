# -*- coding: utf-8 -*-
{
    'name': "jwt_provider",

    'summary': """
        Provide a simple rest using jwt for odoo""",

    'description': """
        Key features:
         - jwt supported
         - Login via endpoint
         - MechSculpt ESS mobile API: leave, overtime and payslip screens (20.0.1.7.0)
         - MechSculpt hand-off 7 Dec 2026 (20.0.1.8.0): sign-in success data + avatar, Home,
           notices badge, CRM stage tabs / counts / rejection / resubmit / deadline extension,
           attachment preview, devices + notifications (push rfq_rejected), approvers,
           admin team attendance
         - 20.0.1.15.0: break / permission requests take the project of the job sent by the app,
           attendance / overtime report by e-mail (PDF or Excel), push reminders 5 minutes before
           shift start (check-in) and shift end (check-out)
         - 20.0.1.16.0: every push names the app's own sound (channel general_v2, mech_chime / mech_chime.caf),
           one channel + sound per notification type (general_v2, alert_v2, success_v2, pop_v2)
         - 20.0.1.33.0: the expense GST-Status field is the one of paseo_ms_expense.
         - 20.0.1.32.0: CRM approval filters; GST / non GST on expenses and vendors; blood group in the profile;
           "Company - Country"; default job number per work location in the job APIs.
         - 20.0.1.31.0: Approvals menu: APIs to approve / reject CRM (RFQ), overtime, leave and expense requests;
           employee boolean "Approvals" with the modules to show.
         - 20.0.1.30.0: second check-in / check-out reminder at the shift start and end time, only when the
           employee still has not checked in / out.
         - 20.0.1.29.0: automatic attendance check-out switched off; contact persons of a customer
           (list + create); expense paid by / payment methods; company code in the companies API.
         - 20.0.1.24.0: payslip download codes, vendors, employees, claim read / update / resubmit / withdraw,
           claims for another company, signed-in devices and sign out everywhere, overtime update and
           admin overtime for an employee.
         - 20.0.1.23.0: POST /api/mech/attendance takes job_id as the job order's database id (integer), not its name.
         - 20.0.1.22.0: check-in / check-out accept latitude + longitude (hr.attendance in and out latitude / longitude);
           Menu Privileges booleans on the employee Mobile App tab + GET /api/mech/menu-privileges.
         - 20.0.1.21.0: login e-mail shows App Store / Google Play badge images, each linking to its store.
         - 20.0.1.20.0: depends on paseo_ms_job_number; job APIs list only job-number-plan accounts in draft state.
         - 20.0.1.19.0: job list / search / job_orders APIs return draft jobs only (state = 'draft').
         - 20.0.1.18.0: Send App Login Details reads the password from the employee (hidden readable copy), no typing.
         - 20.0.1.17.0: employee header button "Send App Login Details" (existing PIN + app password by e-mail,
           template data/mobile_credentials_mail.xml)
    """,

    'author': "qnts",
    'website': "http://github.com/qnts",
    'license': 'LGPL-3',

    'category': 'Uncategorized',
    'version': '20.0.1.33.0',

    'depends': ['web', 'base_setup', 'auth_signup', 'mail', 'hr', 'hr_attendance', 'hr_expense', 'hr_holidays', 'hr_payroll', 'crm', 'paseo_ms_hrms', 'paseo_ms_target', 'paseo_ms_job_number', 'paseo_ms_account', 'paseo_ms_expense'],

    'external_dependencies': {
        'python': ['PyJWT', 'cryptography', 'requests'],
    },
    'data': [
        'security/ir.access.csv',
        'data/fcm_parameters.xml',
        'data/schedule_reminder_data.xml',
        'data/approval_module_data.xml',
        'data/mobile_credentials_mail.xml',
        'views/user_view.xml',
        'views/res_company_views.xml',
        'views/mobile_request_views.xml',
        'views/mobile_password_wizard_views.xml',
        'views/mobile_app_version_views.xml',
        'views/res_config_settings_views.xml',
        'views/mobile_notification_views.xml',
        'report/mobile_statement_reports.xml',
        'report/time_report_templates.xml',
        'views/time_report_views.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'jwt_provider2/static/src/css/jwt.css',
        ],
    },
    'demo': [
    ],
}

# -*- coding: utf-8 -*-
{
    'name': 'PASEO Overdue Invoice Reminders',
    'version': '20.0.1.0.0',
    'category': 'Accounting/Accounting',
    'summary': 'Polite payment reminders for overdue customer invoices: levels like 3, 15 and 30 days, '
               'one email per customer with all overdue invoices, reviewed before sending',
    'description': """
Overdue Invoice Reminders
=========================

Payment follow-ups for Odoo Community. Every day, overdue customer invoices are grouped into one
reminder per customer, at the level that matches how late they are.

* Reminder levels with their own email: for example 3, 15 and 30 days after the due date
* One email per customer listing every overdue invoice, with the invoice PDFs attached
* Reminders are drafts to review and send; each level can be set to send automatically
* An invoice is reminded once per level, never twice
* Customers can be excluded from reminders
* Every reminder is noted on the invoices; accounting data is never changed
    """,
    'author': 'NxonBytes',
    'license': 'LGPL-3',
    'depends': ['account', 'mail'],
    'data': [
        'security/ir.access.csv',
        'data/nx_invoice_reminder_data.xml',
        'views/nx_invoice_reminder_views.xml',
    ],
    'uninstall_hook': 'uninstall_hook',
    'images': ['static/description/banner.png', 'static/description/screenshot.png'],
    'installable': True,
    'application': False,
    'auto_install': False,
}

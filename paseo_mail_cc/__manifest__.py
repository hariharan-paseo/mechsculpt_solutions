{
    'name': 'CC on Outgoing Emails',
    'author': 'Paseo',
    'version': '20.0.0.0.0',
    'category': 'Discuss',
    'summary': 'Cc on the mail composer, plus a per-company default Cc',
    'description': """
Default CC on Outgoing Emails
=============================

Adds a **Default CC** field on the company form. Every outgoing email sent
by that company is automatically copied to those contacts.

By default, follower notifications (the messages generated when someone posts
in a record's chatter) are excluded, so the CC contacts only receive real
documents: quotations, invoices, delivery slips, and anything sent through a
mail template or the composer.

Tick **CC follower notifications** on the company to include those too.
    """,
    'depends': ['mail'],
    'data': [
        'views/res_company_views.xml',
        'views/mail_template_views.xml',
        'views/mail_compose_message_views.xml',
    ],
    'installable': True,
    'application': False,
    'license': 'LGPL-3',
}

# -*- coding: utf-8 -*-
from markupsafe import Markup

from odoo import _


def send_approval_mail(record, approver, subject, intro, rows):
    """Queue an e-mail to ``approver`` (res.users) about ``record``, and send it right after."""
    env = record.env
    company = record.employee_id.sudo().company_id
    table = Markup('').join(
        Markup('<tr><td style="padding:2px 12px 2px 0;color:#666666;">%s</td><td>%s</td></tr>') % (key, value)
        for key, value in rows if value)
    url = '%s/mail/view?model=%s&res_id=%s' % (record.get_base_url(), record._name, record.id)
    body = Markup('<div style="font-family:Arial,sans-serif;font-size:14px;"><p>%s</p><p>%s</p>'
                  '<table>%s</table><p><a href="%s">%s</a></p></div>') % (
        _("Dear %s,", approver.name), intro, table, url, _("Open and approve"))
    env['mail.mail'].sudo().create({
        'subject': subject,
        'body_html': body,
        'body': body,
        'email_from': company.email_formatted or env.user.email_formatted,
        'email_to': approver.email_formatted,
        'model': record._name,
        'res_id': record.id,
        'auto_delete': False,
    })
    cron = env.ref('mail.ir_cron_mail_scheduler_action', raise_if_not_found=False)
    if cron:
        cron.sudo()._trigger()

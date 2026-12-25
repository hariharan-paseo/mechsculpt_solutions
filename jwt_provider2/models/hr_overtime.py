# -*- coding: utf-8 -*-
"""
Additions to the overtime requests of paseo_ms_hrms:
  * hour columns of the list views shown as HH:MM (time widget)
  * e-mail to the company's Overtime Approver when a request is created
  * push notification to the employee when it is approved or refused
"""
import logging
import re

from odoo import _, api, fields, models
from odoo.tools import format_date, format_datetime

from .mail_util import send_approval_mail

_logger = logging.getLogger(__name__)

HOUR_FIELD = re.compile(r'(^|_)hours?($|_)')     # hours, approved_hours, worked_hours, ...


def apply_time_widget(model, arch):
    """Show every float "hours" column of the lists in ``arch`` with the time widget."""
    for node in arch.xpath('//list//field[@name]'):
        if node.get('widget') not in (None, 'float') or not HOUR_FIELD.search(node.get('name')):
            continue
        comodel = model
        for parent in reversed(list(node.iterancestors('field'))):     # list inside a form
            comodel = model.env[comodel._fields[parent.get('name')].comodel_name]
        field = comodel._fields.get(node.get('name'))
        if field and field.type == 'float':
            node.set('widget', 'float_time')


class HrOvertimeRequest(models.Model):
    _inherit = 'hr.overtime.request'

    mobile_decided_by = fields.Char(string='Decided By', readonly=True, copy=False)
    mobile_decided_on = fields.Datetime(string='Decided On', readonly=True, copy=False)

    @api.model
    def _get_view(self, view_id=None, view_type='form', **options):
        arch, view = super()._get_view(view_id, view_type, **options)
        apply_time_widget(self, arch)
        return arch, view

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        if not self.env.context.get('mech_no_approver_mail'):     # approved at once by an app admin
            for record in records:
                record._mech_mail_approver()
        return records

    def write(self, vals):
        before = {record.id: record.state for record in self} if 'state' in vals else {}
        if 'state' in vals and any(state != vals['state'] for state in before.values()):
            decided = vals['state'] in ('approved', 'refused')
            vals = dict(vals,
                        mobile_decided_by=(self.env.context.get('mech_decided_by') or self.env.user.name)
                        if decided else False,
                        mobile_decided_on=fields.Datetime.now() if decided else False)
        res = super().write(vals)
        if before:
            for record in self:
                if record.state in ('approved', 'refused') and before[record.id] != record.state:
                    record._mech_push_decision()
        return res

    def _mech_mail_approver(self):
        self.ensure_one()
        record = self.sudo()
        employee = record.employee_id
        approver = employee.company_id.hrms_ot_approver_id
        if not approver.email:
            _logger.warning("Overtime %s: no Overtime Approver with an e-mail address", record.id)
            return
        hours = int(round((record.hours or 0.0) * 60))
        send_approval_mail(
            record, approver,
            _("Overtime request of %(employee)s - %(date)s",
              employee=employee.name, date=format_date(record.env, record.date)),
            _("A new overtime request has been created for your approval."),
            [(_("Employee"), employee.name),
             (_("Reference"), record.name),
             (_("Date"), format_date(record.env, record.date)),
             (_("From"), record.start_datetime and format_datetime(
                 record.env, record.start_datetime, tz=employee._get_tz())),
             (_("To"), record.end_datetime and format_datetime(
                 record.env, record.end_datetime, tz=employee._get_tz())),
             (_("Hours"), '%d:%02d' % divmod(hours, 60)),
             (_("Job"), record.job_number.display_name),
             (_("Reason"), record.reason)])

    def _mech_push_decision(self):
        self.ensure_one()
        record = self.sudo()
        approved = record.state == 'approved'
        hours = int(round((record._hrms_paid_hours() if approved else record.hours) * 60))
        reason = record.refuse_reason if not approved and 'refuse_reason' in record._fields else ''
        self.env['mech.mobile.notification'].sudo()._notify(
            record.employee_id,
            'overtime_approved' if approved else 'overtime_rejected',
            {
                'overtime_id': record.id,
                'number': record.name,
                'date': record.date.strftime('%d %b %Y') if record.date else '',
                'hours': '%d:%02d' % divmod(hours, 60),
                'reason': reason or '',
            },
            deep_link='app://overtime/%d' % record.id,
            res_model=record._name, res_id=record.id,
        )


class HrOvertimeMonthly(models.Model):
    _inherit = 'hr.overtime.monthly'

    @api.model
    def _get_view(self, view_id=None, view_type='form', **options):
        arch, view = super()._get_view(view_id, view_type, **options)
        apply_time_widget(self, arch)
        return arch, view

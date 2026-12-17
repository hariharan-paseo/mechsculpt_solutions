# -*- coding: utf-8 -*-
from odoo import api, fields, models

STATUSES = [('downloaded', 'Downloaded'), ('applied', 'Applied'), ('failed', 'Failed'),
            ('rolled_back', 'Crashed & Restored')]


class MechAppBundleEvent(models.Model):
    _name = 'mech.app.bundle.event'
    _description = 'OTA Bundle Device Report'
    _order = 'write_date desc, id desc'
    _rec_name = 'device_id'

    bundle_id = fields.Many2one('mech.app.bundle', required=True, ondelete='cascade', index=True)
    device_id = fields.Char(string='Device', required=True, index=True)
    employee_id = fields.Many2one('hr.employee', ondelete='set null')
    status = fields.Selection(STATUSES, required=True)
    error = fields.Text()
    report_count = fields.Integer(string='Times Reported', default=1)

    # one row per device and status, so the counts are numbers of devices
    _device_status_uniq = models.Constraint(
        'UNIQUE(bundle_id, device_id, status)', "This report is already recorded.")

    @api.model
    def _record(self, bundle, device_id, status, error=None, employee=None):
        event = self.sudo().search([('bundle_id', '=', bundle.id), ('device_id', '=', device_id),
                                    ('status', '=', status)], limit=1)
        values = {'error': error or False}
        if employee:
            values['employee_id'] = employee.id
        if event:
            event.write(dict(values, report_count=event.report_count + 1))
            return event
        return self.sudo().create(dict(values, bundle_id=bundle.id, device_id=device_id, status=status))

"""
One-time codes for payslip downloads (new in 20.0.1.24.0). Only hashes are stored.
No access rules on purpose: only the API (sudo) reads these models.
"""
from datetime import timedelta

from odoo import api, fields, models


class MechPayslipCode(models.Model):
    _name = 'mech.payslip.code'
    _description = 'Payslip download code'
    _order = 'id desc'

    employee_id = fields.Many2one('hr.employee', required=True, ondelete='cascade', index=True)
    payslip_id = fields.Many2one('hr.payslip', required=True, ondelete='cascade', index=True)
    code_hash = fields.Char(required=True)
    expires = fields.Datetime(required=True)
    # False once used, or replaced by a newer code
    usable = fields.Boolean(default=True)
    sent_at = fields.Datetime(required=True)
    # one-time download link, filled when the code was right
    key_hash = fields.Char(index=True)
    key_expires = fields.Datetime()
    key_used = fields.Boolean()

    @api.autovacuum
    def _gc_codes(self):
        self.sudo().search([('expires', '<', fields.Datetime.now() - timedelta(days=1))]).unlink()


class MechPayslipGuard(models.Model):
    _name = 'mech.payslip.guard'
    _description = 'Wrong payslip codes of an employee'

    employee_id = fields.Many2one('hr.employee', required=True, ondelete='cascade')
    failures = fields.Integer()
    locked_until = fields.Datetime()

    _employee_uniq = models.Constraint('UNIQUE(employee_id)', "One record per employee.")

from odoo import api, fields, models


class HrExpense(models.Model):
    _inherit = "hr.expense"

    check_no = fields.Char(string="Check No")
    doc_number = fields.Float(string="Doc. Number")
    gst_status = fields.Selection(
    [
        ('gst', 'GST'),
        ('non_gst', 'Non-GST'),
    ],
    string='GST-Status',
    default='non_gst',
)
    
    job_no = fields.Char(string="Job No")
    related_field_2ce_1jsgf29mb = fields.Boolean(
        string="GSTIN Verified",
        readonly=True,
        related="vendor_id.l10n_in_gstin_verified_status"
    )



class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    cross_expense_ids = fields.One2many('hr.expense', 'employee_id', string='Expenses (all companies)')


class HrDepartment(models.Model):
    _inherit = 'hr.department'

    cross_dept_expense_ids = fields.One2many('hr.expense', 'department_id', string='Expenses (all companies)')

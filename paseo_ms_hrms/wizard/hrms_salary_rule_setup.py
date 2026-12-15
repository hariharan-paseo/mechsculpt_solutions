# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError

# (code, name, category xmlid, sequence, condition, amount, employer_cost)
RULES = {
    'ot': [
        ('HRMS_OT', 'Overtime', 'hr_payroll.ALW', 50,
         "result = payslip.hrms_ot_amount != 0",
         "result = payslip.hrms_ot_amount\nresult_name = 'Overtime (%.2f h)' % payslip.hrms_ot_hours", False),
    ],
    'excess': [
        ('HRMS_OT_EXCESS', 'Excess Overtime (allocated by payroll)', 'hr_payroll.ALW', 52,
         "result = 'HRMS_OT_EXCESS' in inputs",
         "result = inputs['HRMS_OT_EXCESS'].amount\nresult_name = inputs['HRMS_OT_EXCESS'].name", False),
    ],
    'monday': [
        ('HRMS_MON_DBL', 'Double Pay - Monday after Sunday Work', 'hr_payroll.ALW', 53,
         "result = payslip.hrms_monday_double_days > 0",
         "result = payslip.hrms_monday_double_amount\n"
         "result_name = 'Double pay for %s Monday(s)' % payslip.hrms_monday_double_days", False),
    ],
}


class HrmsSalaryRuleSetup(models.TransientModel):
    _name = 'hrms.salary.rule.setup'
    _description = 'Install HRMS Salary Rules into Structures'

    structure_ids = fields.Many2many('hr.payroll.structure', string='Salary Structures', required=True)
    add_ot = fields.Boolean(string='Overtime (up to monthly allowed hours)', default=True)
    add_excess = fields.Boolean(string='Excess overtime (input rule for payroll to allocate)', default=True)

    add_monday = fields.Boolean(string='Double Monday pay after Sunday work', default=True)

    def action_install(self):
        self.ensure_one()
        Rule = self.env['hr.salary.rule']
        wanted = [k for k, flag in (('ot', self.add_ot), ('excess', self.add_excess), ('monday', self.add_monday)) if flag]
        if not wanted:
            raise UserError(_("Select at least one rule set."))
        created = 0
        for struct in self.structure_ids:
            for key in wanted:
                for code, name, cat, seq, cond, amount, employer in RULES[key]:
                    existing = Rule.search([('code', '=', code), ('struct_ids', 'in', struct.id)], limit=1)
                    if existing:
                        continue
                    category = self.env.ref(cat, raise_if_not_found=False)
                    Rule.create({
                        'name': name, 'code': code, 'sequence': seq,
                        'struct_ids': [(4, struct.id)],
                        'category_ids': [(6, 0, category.ids)] if category else False,
                        'input_usage_payslip': key == 'excess',
                        'condition_select': 'python', 'condition_python': cond,
                        'amount_select': 'code', 'amount_python_compute': amount,
                        'appears_on_payslip': 'non_zero',
                        'appears_on_employee_cost_dashboard': employer,
                    })
                    created += 1
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'title': _('Salary rules installed'),
            'message': _('%s rule(s) added. Rules that already existed were left untouched.', created),
            'type': 'success'}}


class HrmsOtExcessAllocate(models.TransientModel):
    _name = 'hrms.ot.excess.allocate'
    _description = 'Allocate Excess Overtime on Payslip'

    payslip_id = fields.Many2one('hr.payslip', required=True, ondelete='cascade')
    struct_id = fields.Many2one(related='payslip_id.struct_id')
    excess_hours = fields.Float(related='payslip_id.hrms_ot_excess_hours', string='OT Hours above Cap')
    suggested_amount = fields.Float(related='payslip_id.hrms_ot_excess_amount', string='Suggested Value')
    salary_rule_id = fields.Many2one(
        'hr.salary.rule', string='Allocate To (salary rule)', required=True,
        domain="[('struct_ids', 'in', struct_id), '|', '|', ('condition_select', '=', 'property_input'), "
               "('amount_select', '=', 'property_input'), ('input_usage_payslip', '=', True)]",
        default=lambda self: self.env['hr.salary.rule'].search([('code', '=', 'HRMS_OT_EXCESS')], limit=1))
    amount = fields.Float(string='Amount to Pay', required=True)

    @api.onchange('payslip_id')
    def _onchange_payslip_id(self):
        self.amount = self.payslip_id.hrms_ot_excess_amount

    def action_allocate(self):
        self.ensure_one()
        if self.payslip_id.state != 'draft':
            raise UserError(_("Only draft payslips can be changed."))
        self.env['hr.payslip.input'].create({
            'payslip_id': self.payslip_id.id, 'salary_rule_id': self.salary_rule_id.id, 'amount': self.amount,
            'name': _("Excess OT (%.2f h)", self.excess_hours)})
        self.payslip_id.message_post(body=_("Excess OT of %(h).2f h allocated to %(rule)s: %(amt).2f",
                                            h=self.excess_hours, rule=self.salary_rule_id.name, amt=self.amount))
        return {'type': 'ir.actions.act_window_close'}

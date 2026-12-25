"""
Expense claims from the mobile app (new fields in 20.0.1.24.0).
"""
import re

from odoo import api, fields, models

CLAIM_SEQUENCE_CODE = 'mech.expense.claim'


def invoice_key(number):
    '''Invoice numbers are compared without upper/lower case and spaces.'''
    return re.sub(r'\s+', '', number or '').lower() or False


class ResCompany(models.Model):
    _inherit = 'res.company'

    mobile_claim_code = fields.Char(
        string='Claim Number Code', size=6,
        help="Company code in expense claim numbers, e.g. HM gives EXP-HM-26-1052. "
             "Empty: taken from the company name.")

    def _mobile_claim_prefix(self):
        self.ensure_one()
        if self.mobile_claim_code:
            return self.mobile_claim_code.strip().upper()
        capitals = ''.join(re.findall(r'[A-Z]', self.name or ''))
        letters = ''.join(re.findall(r'[A-Za-z]', self.name or ''))
        return (capitals if len(capitals) >= 2 else letters)[:2].upper() or 'CO'


class HrExpense(models.Model):
    _inherit = 'hr.expense'

    mobile_claim_number = fields.Char(string='Claim Number', readonly=True, copy=False, index=True)
    mobile_purchase_person_id = fields.Many2one(
        'hr.employee', string='Purchase Person', help='Employee who made the purchase.')
    mobile_submitted_by_id = fields.Many2one(
        'hr.employee', string='Submitted By (App)', readonly=True, copy=False)
    mobile_invoice_number = fields.Char(string='Vendor Invoice Number', size=64, copy=False)
    mobile_invoice_key = fields.Char(compute='_compute_mobile_invoice_key', store=True, index=True)
    mobile_claim_company = fields.Boolean(
        string='Claimed For Another Company', readonly=True, copy=False,
        help="Set by the app when the employee claims for a company other than their own.")
    mobile_decided_by_id = fields.Many2one('res.users', string='Decided By', readonly=True, copy=False)
    mobile_decided_on = fields.Datetime(string='Decided On', readonly=True, copy=False)
    mobile_decision_reason = fields.Text(string='Decision Reason', readonly=True, copy=False)

    @api.depends('mobile_invoice_number')
    def _compute_mobile_invoice_key(self):
        for expense in self:
            expense.mobile_invoice_key = invoice_key(expense.mobile_invoice_number)

    def _check_company(self, fnames=None):
        '''A claim made in the app for another company keeps the employee of the own company.'''
        # sudo: an approver without HR rights cannot read the employee record
        other = self.filtered(lambda e: e.mobile_claim_company
                              and e.sudo().employee_id.company_id != e.company_id)
        if self - other:
            super(HrExpense, self - other)._check_company(fnames)
        if other:
            if fnames is None or {'company_id', 'company_ids'} & set(fnames):
                fnames = list(other._fields)
            # company_id has to be left out too: it would make the check cover every field again
            super(HrExpense, other)._check_company(
                [f for f in fnames if f not in ('employee_id', 'company_id', 'company_ids')])

    def _mobile_assign_claim_number(self):
        Sequence = self.env['ir.sequence'].sudo()
        for expense in self.sudo().filtered(lambda e: not e.mobile_claim_number):
            company = expense.company_id
            sequence = Sequence.search([('code', '=', CLAIM_SEQUENCE_CODE),
                                        ('company_id', '=', company.id)], limit=1)
            if not sequence:
                sequence = Sequence.create({
                    'name': 'Expense claim numbers - %s' % company.name,
                    'code': CLAIM_SEQUENCE_CODE,
                    'company_id': company.id,
                    'use_date_range': True,          # numbering starts again every year
                    'padding': 4,
                })
            today = fields.Date.context_today(expense)
            expense.mobile_claim_number = 'EXP-%s-%s-%s' % (
                company._mobile_claim_prefix(), today.strftime('%y'),
                sequence.next_by_id(sequence_date=today))

    def _mobile_share_work_contact(self):
        '''The reimbursement is booked in the claim's company with the employee's work contact
        as partner. Odoo refuses that while the contact belongs to the employee's own company.'''
        for expense in self.sudo().filtered('mobile_claim_company'):
            contact = expense.employee_id.work_contact_id
            if contact.company_id and contact.company_id != expense.company_id:
                contact.company_id = False

    @api.model_create_multi
    def create(self, vals_list):
        expenses = super().create(vals_list)
        expenses._mobile_share_work_contact()
        return expenses

    def write(self, vals):
        state = vals.get('approval_state') if 'approval_state' in vals else None
        if 'approval_state' in vals:
            if state in ('approved', 'refused'):
                vals = dict(vals, mobile_decided_by_id=self.env.uid, mobile_decided_on=fields.Datetime.now())
            else:                                       # reset or submitted again
                vals = dict(vals, mobile_decided_by_id=False, mobile_decided_on=False,
                            mobile_decision_reason=False)
        res = super().write(vals)
        if 'mobile_claim_company' in vals or 'company_id' in vals:
            self._mobile_share_work_contact()
        if state in ('submitted', 'approved'):
            self._mobile_assign_claim_number()
        return res

    def _do_refuse(self, reason):
        res = super()._do_refuse(reason)
        self.sudo().write({'mobile_decision_reason': reason})
        return res

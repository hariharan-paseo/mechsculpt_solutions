# -*- coding: utf-8 -*-
"""Data behind the company salary slip (report/hrms_payslip_report.xml).

The printed layout copies the client's Excel salary slip: worker particulars, then one grid of
three side-by-side blocks (EARNINGS | DEDUCTION | EMPLOYER) whose rows stay aligned, then the
GROSS PAY / NET PAY row, the GIRO note and the remarks.

What prints on which row is configuration, not code:
* Salary Rule  > "Salary Slip Row"       : the row a rule's amount is printed on.
* Work Entry / Time Off Type > "Salary Slip Leave Line" : the Leave Management line it counts in.
* Overtime rows (1.5 / 2.0 / Constant / Public holiday) are split from the approved OT requests and
  reconciled to the payslip's overtime line.
"""
from collections import OrderedDict, defaultdict
from datetime import date

from dateutil.relativedelta import relativedelta

from odoo import api, fields, models

# ---------------------------------------------------------------------------- slip layout
ALLOWANCE_ROWS = [
    ('shift', 'Shift'), ('site', 'Site'), ('transport', 'Transport'), ('mobile', 'Mobile Phone'),
    ('medical', 'Medical'), ('meal', 'Meal/Food'), ('air_ticket', 'Air Ticket'),
    ('accommodation', 'Accommodation'), ('salary_in_lieu', 'Salary in lieu of'), ('avc', 'AVC'),
    ('mvc', 'MVC'), ('performance', 'Performance Allowance'),
]
# Employee CPF is printed on the first DEDUCTION row, level with the BASIC header.
DEDUCTION_ROWS = [
    ('cpf_ee', 'Employee CPF'), ('loan', 'Loan/Advance'), ('tax', 'Income Tax Retention'),
    ('absent', 'Absent W/O Leave'), ('penalty', 'Penalty'), ('no_pay_leave', 'No Pay Leave'),
    ('over_payment', 'Over Payment'), ('damage', 'Damage of Property'),
    ('food_accom', 'Food/Accomodation'), ('misc', 'Miscellaneous'), ('sinda', 'SINDA'),
]
LEAVE_ROWS = [
    ('AL', 'AL'), ('ML', 'ML'), ('NPL', 'Absent(NPL)'), ('NW', 'NW'), ('AWOL', 'AWOL'), ('RET', 'Retention'),
]
SLIP_ROW_SELECTION = (
    [('basic', 'Earnings - Basic Salary'), ('overtime', 'Earnings - Overtime Pay (split automatically)')]
    + [(key, 'Allowance - %s' % label) for key, label in ALLOWANCE_ROWS]
    + [('other_earning', 'Allowance - Other Earnings')]
    + [(key, 'Deduction - %s' % label) for key, label in DEDUCTION_ROWS]
    + [('cpf_er', 'Employer - Employer CPF'), ('hide', 'Do not print')]
)
DEDUCTION_KEYS = {key for key, _label in DEDUCTION_ROWS}
# Rules that print correctly without being tagged.
DEFAULT_ROWS = {'BASIC': 'basic', 'HRMS_OT': 'overtime'}
SIGNATURE_ROWS = 2          # height of the "Employee's Signature & Date" box
GRID_COLUMNS = (4, 2, 3)    # columns of the EARNINGS / DEDUCTION / EMPLOYER blocks


def _money(value):
    return '{:,.2f}'.format(value or 0.0)


def _num(value):
    """25.0 -> '25', 1.5 -> '1.5', 0 -> ''."""
    return ('%.2f' % value).rstrip('0').rstrip('.') if value else ''


def _cell(text='', colspan=1, css='', rowspan=1):
    return {'t': text, 'cs': colspan if colspan > 1 else None,
            'rs': rowspan if rowspan > 1 else None, 'c': css or None}


def _blank(columns):
    return [_cell() for _i in range(columns)]


# ---------------------------------------------------------------------------- configuration fields
class HrSalaryRule(models.Model):
    _inherit = 'hr.salary.rule'

    hrms_slip_row = fields.Selection(
        SLIP_ROW_SELECTION, string='Salary Slip Row',
        help="Row of the company salary slip this rule is printed on.\n"
             "Untagged rules: BASIC -> Basic Salary, HRMS_OT -> Overtime, other Allowance-category rules -> "
             "Other Earnings, other Deduction-category rules -> Miscellaneous, anything else is not printed.")


class HrWorkEntryType(models.Model):
    _inherit = 'hr.work.entry.type'

    hrms_leave_key = fields.Selection(
        LEAVE_ROWS, string='Salary Slip Leave Line',
        help="Leave Management line of the salary slip that counts the days of this type.")


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    hrms_employee_no = fields.Char(
        string='Employee No.', groups='hr.group_hr_user', copy=False,
        help="Printed as EMPLOYEE NO. on the salary slip (e.g. E1008).")


# ---------------------------------------------------------------------------- payslip
class HrPayslip(models.Model):
    _inherit = 'hr.payslip'

    def action_print_hrms_payslip(self):
        return self.env.ref('paseo_ms_hrms.action_report_hrms_payslip').report_action(self)

    # ------------------------------------------------------------------ small helpers
    @staticmethod
    def _hrms_first(record, *names):
        """Value of the first of `names` that exists on `record` and is set."""
        for name in names:
            if name in record._fields and record[name]:
                return record[name]
        return False

    def _hrms_currency_label(self):
        currency = self.company_id.currency_id
        return 'S$' if currency.name == 'SGD' else (currency.symbol or currency.name)

    def _hrms_pay_day(self):
        self.ensure_one()
        paid = self._hrms_first(self, 'paid_date')
        if paid:
            return paid
        nxt = self.date_to + relativedelta(months=1)
        last_day = (nxt + relativedelta(day=31)).day
        return nxt.replace(day=min(self.company_id.hrms_payday or 7, last_day))

    def _hrms_commencement(self):
        self.ensure_one()
        emp, version = self.employee_id.sudo(), self.version_id.sudo()
        if 'version_ids' in emp._fields:
            starts = [d for d in emp.version_ids.mapped('contract_date_start') if d]
            if starts:
                return min(starts)
        return (self._hrms_first(emp, 'first_contract_date')
                or self._hrms_first(version, 'contract_date_start', 'date_start'))

    def _hrms_days_worked(self):
        """Days (hourly staff: hours) of normal attendance on the payslip."""
        self.ensure_one()
        lines = self.sudo().worked_days_line_ids
        attendance = lines.filtered(lambda l: l.code == 'WORK100') or lines.filtered(
            lambda l: l.is_paid and not l.work_entry_type_id.hrms_leave_key
            and not ('is_leave' in l.work_entry_type_id._fields and l.work_entry_type_id.is_leave))
        if self.version_id.sudo().wage_type == 'hourly':
            return sum(attendance.mapped('number_of_hours'))
        return sum(attendance.mapped('number_of_days'))

    # ------------------------------------------------------------------ overtime
    def _hrms_ot_breakdown(self):
        """[(label, rate per hour, hours, amount)] for 1.5x / 2.0x / constant / public holiday
        (+ a row for any other multiplier). Mirrors the monthly-cap logic of _compute_hrms_ot."""
        self.ensure_one()
        slip, emp, version, company = self.sudo(), self.employee_id.sudo(), self.version_id.sudo(), self.company_id
        buckets = OrderedDict([('1.5', [0.0, 0.0]), ('2', [0.0, 0.0]), ('constant', [0.0, 0.0]), ('ph', [0.0, 0.0])])
        requests = self.env['hr.overtime.request'].sudo().search([
            ('employee_id', '=', emp.id), ('state', '=', 'approved'),
            ('date', '>=', slip.date_from), ('date', '<=', slip.date_to)], order='start_datetime')
        if requests:
            mode = requests[0]._hrms_mode(emp, version)
            if mode == 'fixed_amount':
                buckets['constant'] = [sum(r._hrms_paid_hours() for r in requests), version.hrms_ot_fixed_amount]
            else:
                cap, running = company.hrms_ot_monthly_cap, 0.0
                base = requests[0]._hrms_hourly_base(emp, version)
                for req in requests:
                    hours = req._hrms_paid_hours()
                    allowed = hours if not cap else max(min(hours, cap - running), 0.0)
                    running += hours
                    if not allowed:
                        continue
                    per_hour = (req.amount / hours) if hours else 0.0
                    if mode == 'fixed_hourly':
                        key = 'constant'
                    elif req.day_type == 'public_holiday':
                        key = 'ph'
                    else:
                        key = '%g' % (round(per_hour / base, 2) if base else 0.0)
                    bucket = buckets.setdefault(key, [0.0, 0.0])
                    bucket[0] += allowed
                    bucket[1] += allowed * per_hour
        labels = {'1.5': '1.5 TIMES', '2': '2.0 TIMES', 'constant': 'CONSTANT', 'ph': 'PUBLIC HOLIDAY'}
        extras = sorted((k for k in buckets if k not in labels), key=float)
        rows = []
        for key in list(labels) + extras:
            hours, amount = buckets[key]
            rows.append([labels.get(key) or '%s TIMES' % key, (amount / hours) if hours else 0.0,
                         hours, round(amount, 2)])
        return rows

    # ------------------------------------------------------------------ leave
    def _hrms_leave_summary(self):
        """{leave key: [days this payslip, days year to date]} from the payslips' worked days,
        so the slip shows exactly what payroll counted."""
        self.ensure_one()
        slip = self.sudo()
        year_slips = slip.search([
            ('employee_id', '=', slip.employee_id.id), ('state', '!=', 'cancel'),
            ('date_from', '>=', date(slip.date_to.year, 1, 1)), ('date_to', '<=', slip.date_to)]) | slip
        if 'credit_note' in slip._fields:
            year_slips = year_slips.filtered(lambda s: not s.credit_note or s == slip)
        result = {key: [0.0, 0.0] for key, _label in LEAVE_ROWS}
        for line in year_slips.worked_days_line_ids:
            key = line.work_entry_type_id.hrms_leave_key
            if not key:
                continue
            result[key][1] += line.number_of_days
            if line.payslip_id == slip:
                result[key][0] += line.number_of_days
        return result

    # ------------------------------------------------------------------ amounts per slip row
    def _hrms_rule_amounts(self):
        """({row key: amount}, gross, net). Deductions and employer contributions are made positive."""
        self.ensure_one()
        amounts, gross, net = defaultdict(float), None, None
        for line in self.sudo().line_ids:
            rule = line.salary_rule_id
            code = line.code or rule.code
            if code == 'GROSS':
                gross = line.total
                continue
            if code == 'NET':
                net = line.total
                continue
            key = rule.hrms_slip_row or DEFAULT_ROWS.get(code)
            if not key:
                categories = rule.category_ids | rule.category_ids.mapped('parent_id')
                codes = set(categories.mapped('code'))
                key = 'other_earning' if 'ALW' in codes else 'misc' if 'DED' in codes else 'hide'
            if key == 'hide':
                continue
            if key in DEDUCTION_KEYS or key == 'cpf_er':
                amounts[key] += abs(line.total)
            else:
                amounts[key] += line.total
        return amounts, gross, net

    # ------------------------------------------------------------------ report values
    def _hrms_report_values(self):
        self.ensure_one()
        slip = self.sudo()
        emp, version, company = slip.employee_id.sudo(), slip.version_id.sudo(), slip.company_id
        amounts, gross, net = slip._hrms_rule_amounts()

        # overtime rows always add up to the payslip's overtime line
        ot_rows, ot_paid = slip._hrms_ot_breakdown(), amounts.get('overtime', 0.0)
        if not ot_paid:
            ot_rows = [[label, 0.0, 0.0, 0.0] for label, _rate, _hours, _amount in ot_rows]
        else:
            diff = round(ot_paid - sum(row[3] for row in ot_rows), 2)
            if diff:
                ot_rows[2][3] += diff

        allowances = [(label, amounts.get(key, 0.0)) for key, label in ALLOWANCE_ROWS]
        if amounts.get('other_earning'):
            allowances.append(('Other Earnings', amounts['other_earning']))
        deductions = [(label, amounts.get(key, 0.0)) for key, label in DEDUCTION_ROWS]
        if gross is None:
            gross = amounts.get('basic', 0.0) + ot_paid + sum(a for _l, a in allowances)
        if net is None:
            net = gross - sum(a for _l, a in deductions)

        cur = slip._hrms_currency_label()

        # ---- EARNINGS block (4 columns: label | rate / days | hours | amount)
        left = [
            [_cell('EARNINGS', 4, 'hd')],
            [_cell('BASIC', 1, 'b c'), _cell('NO. OF DAYS/HOURS WORKED', 2, 'sm'),
             _cell('BASIC SALARY (%s)' % cur, 1, 'sm')],
            [_cell(), _cell(_num(round(slip._hrms_days_worked(), 2)), 2, 'c'),
             _cell(_money(amounts.get('basic')), 1, 'r b')],
            [_cell('OVERTIME PAY', 4, 'b')],
        ]
        left += [[_cell(label), _cell('$' + _money(rate), 1, 'r'), _cell(_num(round(hours, 2)), 1, 'c'),
                  _cell(_money(amount), 1, 'r b')] for label, rate, hours, amount in ot_rows]
        while len(left) < 10:                                   # ALLOWANCE title sits on row 11
            left.append(_blank(4))
        left.append([_cell('ALLOWANCE/REIMBURSEMENT', 4, 'sec')])
        left += [[_cell(label, 3), _cell(_money(amount), 1, 'r b')] for label, amount in allowances]

        # ---- DEDUCTION block (2 columns)
        mid = [[_cell('DEDUCTION', 2, 'hd')]]
        mid += [[_cell(label), _cell(_money(amount), 1, 'r')] for label, amount in deductions]

        # ---- EMPLOYER block (3 columns)
        leave = slip._hrms_leave_summary()
        right = [
            [_cell('EMPLOYER', 3, 'hd')],
            [_cell('Employer CPF', 2), _cell(_money(amounts.get('cpf_er')), 1, 'r')],
            _blank(3),
            [_cell('Leave Management', 3, 'lm')],
            [_cell('Description', 1, 'sm'), _cell('Current', 1, 'sm'), _cell('Cumulative', 1, 'sm')],
        ]
        right += [[_cell(label), _cell(_num(leave[key][0]), 1, 'c'), _cell(_num(leave[key][1]), 1, 'c')]
                  for key, label in LEAVE_ROWS]

        # ---- align the three blocks, signature box at the bottom right, then GROSS / NET
        body_rows = max(len(left), len(mid), len(right) + SIGNATURE_ROWS)
        left += [_blank(4) for _i in range(body_rows - len(left))]
        mid += [_blank(2) for _i in range(body_rows - len(mid))]
        right += [_blank(3) for _i in range(body_rows - SIGNATURE_ROWS - len(right))]
        right.append([_cell("Employee's Signature & Date", 3, 'sig', rowspan=SIGNATURE_ROWS)])
        right += [[] for _i in range(SIGNATURE_ROWS - 1)]       # covered by the rowspan
        left.append([_cell('GROSS PAY', 3, 'hd'), _cell(_money(gross), 1, 'r b')])
        mid.append([_cell('NET PAY', 1, 'hd'), _cell(_money(net), 1, 'r b')])
        right.append([_cell('', 3, 'nb')])
        grid = [left[i] + mid[i] + right[i] for i in range(len(left))]

        street2_line = ', '.join(part for part in [
            company.street2,
            ' '.join(p for p in [company.city or company.country_id.name, company.zip] if p),
        ] if part)
        start = slip._hrms_commencement()
        return {
            'company': company,
            'address_lines': [line for line in [company.street, street2_line] if line],
            'period': slip.date_to.strftime('%B %Y').upper(),
            'name': emp.name or '',
            'job_title': emp.job_title or emp.job_id.name or '',
            'ic_no': slip._hrms_first(emp, 'identification_id') or slip._hrms_first(version, 'identification_id') or '',
            'employee_no': slip._hrms_first(emp, 'hrms_employee_no', 'registration_number') or '',
            'pay_day': slip._hrms_pay_day().strftime('%d.%m.%Y'),
            'commence': start.strftime('%d.%m.%Y') if start else '',
            'grid': grid,
            'remarks': slip._hrms_first(slip, 'note') or '',
        }

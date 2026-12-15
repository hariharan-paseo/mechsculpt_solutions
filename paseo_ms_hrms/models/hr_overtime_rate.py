# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


class HrOvertimeRate(models.Model):
    _name = 'hr.overtime.rate'
    _description = 'Overtime Policy Line'
    _order = 'company_id, sequence, id'

    sequence = fields.Integer(default=10)
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company, index=True)
    day_type = fields.Selection([
        ('normal', 'Normal working day'),
        ('sunday', 'Sunday / rest day'),
        ('public_holiday', 'Public holiday / festival'),
    ], required=True, default='normal')
    nationality_mode = fields.Selection([
        ('all', 'All employees'),
        ('include', 'Only these nationalities'),
        ('exclude', 'All except these nationalities'),
    ], required=True, default='all')
    country_ids = fields.Many2many('res.country', 'hrms_overtime_rate_country_rel', 'rate_id', 'country_id',
                                   string='Nationalities')
    hour_from = fields.Float(string='From OT hour', help="Cumulative OT hours in the day where this band starts.")
    hour_to = fields.Float(string='To OT hour', help="Where the band ends. 0 = no upper limit.")
    multiplier = fields.Float(required=True, default=1.5, string='Rate (x hourly)')
    name = fields.Char(compute='_compute_name')
    calc_type = fields.Selection([
        ('multiplier', 'Hourly rate x multiplier'),
        ('fixed_rate', 'Fixed amount per hour'),
        ('day_salary', 'Day salary x multiplier (once per day)'),
    ], required=True, default='multiplier')
    fixed_rate = fields.Float(string='Fixed rate / hour')

    @api.depends('day_type', 'hour_from', 'hour_to', 'multiplier')
    def _compute_name(self):
        for rec in self:
            upper = rec.hour_to or '+'
            day = dict(rec._fields['day_type'].selection).get(rec.day_type, '')
            rec.name = _("%(day)s: hours %(a)s-%(b)s x%(m)s", day=day, a=rec.hour_from, b=upper, m=rec.multiplier)

    @api.constrains('hour_from', 'hour_to')
    def _check_hours(self):
        for rec in self:
            if rec.hour_to and rec.hour_to <= rec.hour_from:
                raise ValidationError(_("'To OT hour' must be greater than 'From OT hour'."))

    @api.constrains('company_id', 'day_type', 'nationality_mode', 'country_ids', 'hour_from', 'hour_to')
    def _check_overlap(self):
        """Bands of the same scope are summed by _amount_for, so a duplicated or overlapping line
        would pay the same OT hour twice. Block it at save time."""
        for rec in self:
            siblings = self.search([
                ('id', '!=', rec.id), ('company_id', '=', rec.company_id.id),
                ('day_type', '=', rec.day_type), ('nationality_mode', '=', rec.nationality_mode)])
            r_end = rec.hour_to or float('inf')
            for other in siblings:
                if rec.nationality_mode != 'all' and other.country_ids != rec.country_ids:
                    continue
                o_end = other.hour_to or float('inf')
                if rec.hour_from < o_end and other.hour_from < r_end:
                    raise ValidationError(_(
                        "Overtime policy line '%(new)s' overlaps existing line '%(old)s' for %(company)s. "
                        "Remove the duplicate line or adjust the hour bands.",
                        new=rec.name, old=other.name, company=rec.company_id.name))

    # models/hr_overtime_rate.py  (replace _get_bands and _amount_for)
    @api.model
    def _get_lines(self, employee, day_type):
        lines = self.search([('company_id', '=', employee.company_id.id), ('day_type', '=', day_type)])
        nat = employee.country_id

        def matches(line):
            if line.nationality_mode == 'all':
                return True
            inside = nat in line.country_ids
            return inside if line.nationality_mode == 'include' else not inside

        matched = lines.filtered(matches)
        specific = matched.filtered(lambda l: l.nationality_mode != 'all')
        return (specific or matched).sorted('hour_from')

    @api.model
    def _amount_for(self, employee, day_type, hours_before, hours, hourly, day_salary=0.0):
        lines = self._get_lines(employee, day_type)
        if not lines:
            return hours * hourly * (1.5 if day_type == 'normal' else 2.0)
        total, start, end = 0.0, hours_before, hours_before + hours
        for line in lines:
            b_from, b_end = line.hour_from, (line.hour_to or float('inf'))
            overlap = min(end, b_end) - max(start, b_from)
            if overlap <= 0:
                continue
            if line.calc_type == 'fixed_rate':
                total += overlap * line.fixed_rate
            elif line.calc_type == 'day_salary':
                if start <= b_from:  # band entered in this request -> pay once for the day
                    total += day_salary * line.multiplier
            else:
                total += overlap * hourly * line.multiplier
        last = lines[-1]  # hours beyond a closed last multiplier band
        if last.calc_type == 'multiplier' and last.hour_to and end > last.hour_to:
            total += (end - max(start, last.hour_to)) * hourly * last.multiplier
        return total

from dateutil.relativedelta import relativedelta

from odoo import Command, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import date_utils
from odoo.tools.misc import format_date

# achievement basis -> model holding the employee salesperson
BASIS_MODELS = {
    'order': 'sale.order',
    'invoice': 'account.move',
}
# model -> ir.config_parameter storing the id of its employee salesperson field
SALESPERSON_FIELD_PARAMS = {
    'sale.order': 'sale_employee_target.order_field_id',
    'account.move': 'sale_employee_target.invoice_field_id',
}
PERIOD_MONTHS = {
    'month': 1,
    'quarter': 3,
    'year': 12,
}
MAX_PERIODS = 120
# fields a confirmed target can no longer change
LOCKED_FIELDS = {
    'employee_id',
    'company_ids',
    'basis',
    'date_from',
    'date_to',
    'period_type',
    'currency_id',
}



class SaleEmployeeTarget(models.Model):
    _name = 'sale.employee.target'
    _description = "Salesperson Target"
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'date_from desc, employee_id, id'
    _check_company_auto = True

    def _default_date_from(self):
        return self._get_fiscal_year()[0]

    def _default_date_to(self):
        return self._get_fiscal_year()[1]

    name = fields.Char(string="Target", compute='_compute_name', store=True, readonly=False)
    employee_id = fields.Many2one(
        'hr.employee',
        string="Salesperson",
        required=True,
        index=True,
        tracking=True,
        check_company=True,
    )
    team_id = fields.Many2one('crm.team', string="Sales Team", tracking=True, check_company=True)
    # main company: always one of the target's companies (the salesperson's when possible);
    # it drives access rights and the company checks
    company_id = fields.Many2one(
        'res.company', string="Main Company", required=True, index=True,
        compute='_compute_company_id', store=True, readonly=False, precompute=True,
    )
    company_ids = fields.Many2many(
        'res.company',
        'sale_employee_target_company_rel',
        'target_id',
        'company_id',
        string="Companies",
        required=True,
        default=lambda self: self.env.company,
        tracking=True,
    )
    currency_id = fields.Many2one(
        'res.currency',
        string="Target Currency",
        required=True,
        default=lambda self: self.env.company.currency_id,
        tracking=True,
        help="Currency the target amounts are set in. It must be the currency of every company of the "
             "target. Orders and invoices in another document currency are converted into it at the rate "
             "of their own date.",
    )
    company_currency_id = fields.Many2one(related='company_id.currency_id', string="Company Currency")
    date_from = fields.Date(string="From", required=True, tracking=True, default=_default_date_from)
    date_to = fields.Date(string="To", required=True, tracking=True, default=_default_date_to)
    period_type = fields.Selection(
        selection=[
            ('quarter', "Quarterly"),
            ('month', "Monthly"),
            ('year', "Yearly"),
        ],
        string="Target Frequency",
        required=True,
        default='quarter',
        tracking=True,
    )
    basis = fields.Selection(
        selection=[
            ('order', "Confirmed Sales Orders"),
            ('invoice', "Posted Invoices"),
        ],
        string="Achievement Based On",
        required=True,
        default='order',
        tracking=True,
        help="Confirmed Sales Orders: untaxed amount of confirmed orders, by order date.\n"
             "Posted Invoices: untaxed amount of posted customer invoices minus credit notes, "
             "by invoice date.",
    )
    period_target = fields.Monetary(
        string="Target per Period",
        help="Applied to every period. Each period can still be changed afterwards.",
    )
    line_ids = fields.One2many('sale.employee.target.line', 'target_id', string="Periods", copy=True)
    target_amount = fields.Monetary(string="Total Target", compute='_compute_amounts', store=True)
    achieved_amount = fields.Monetary(string="Achieved", compute='_compute_amounts', store=True)
    balance_amount = fields.Monetary(string="Balance", compute='_compute_amounts', store=True)
    # no aggregate: an average of rates is not the rate of the totals
    achievement_rate = fields.Float(
        string="Achievement (%)",
        compute='_compute_amounts',
        store=True,
        aggregator=None,
    )
    state = fields.Selection(
        selection=[
            ('draft', "Draft"),
            ('confirmed', "Confirmed"),
        ],
        string="Status",
        required=True,
        default='draft',
        tracking=True,
        copy=False,
    )
    salesperson_field_missing = fields.Boolean(compute='_compute_salesperson_field_missing')

    _date_check = models.Constraint(
        'CHECK (date_from <= date_to)',
        "The start date of a target must be before its end date.",
    )

    @api.depends('company_ids', 'employee_id')
    def _compute_company_id(self):
        for target in self:
            employee_company = target.employee_id.sudo().company_id
            if employee_company and employee_company in target.company_ids:
                target.company_id = employee_company
            elif target.company_ids and target.company_id not in target.company_ids:
                target.company_id = target.company_ids[:1]
            elif not target.company_id:
                target.company_id = target.company_ids[:1] or self.env.company

    @api.constrains('company_id', 'company_ids')
    def _check_main_company(self):
        for target in self:
            if target.company_id not in target.company_ids:
                raise ValidationError(self.env._(
                    "The main company of %(target)s must be one of its companies.", target=target.display_name))

    @api.onchange('employee_id')
    def _onchange_employee_company(self):
        """Picking a salesperson adds his company when it uses the target currency."""
        company = self.employee_id.sudo().company_id
        if company and company not in self.company_ids \
                and (not self.company_ids or company.currency_id == self.currency_id):
            self.company_ids |= company

    def _paseo_currency_mismatch(self):
        """Companies of the target whose currency is not the target currency."""
        self.ensure_one()
        return self.company_ids.sudo().filtered(lambda company: company.currency_id != self.currency_id)

    @api.constrains('company_ids', 'currency_id')
    def _check_company_currency(self):
        """A target is set only for companies working in the target currency."""
        for target in self:
            other = target._paseo_currency_mismatch()
            if other:
                raise ValidationError(self.env._(
                    "You can't save %(target)s: the target currency is %(currency)s, but these companies "
                    "use another currency: %(companies)s.\n\nOnly companies with the same currency as the target can be "
                    "selected. Create a separate target for the other currency.",
                    target=target.display_name or self.env._('this target'),
                    currency=target.currency_id.name,
                    companies=', '.join('%s (%s)' % (c.name, c.currency_id.name) for c in other)))

    @api.onchange('company_ids', 'currency_id')
    def _onchange_company_currency(self):
        """The target currency follows the companies; warn at once on a mismatch."""
        companies = self.company_ids.sudo()
        if self.state != 'draft' or not companies:
            return None
        currencies = companies.currency_id
        if len(currencies) == 1 and self.currency_id != currencies:
            self.currency_id = currencies
            return None
        other = self._paseo_currency_mismatch()
        if not other:
            return None
        return {'warning': {
            'title': self.env._('Different currency'),
            'message': self.env._(
                "Only companies with the same currency as the target (%(currency)s) can be selected. "
                "Remove %(companies)s or create a separate target for them.",
                currency=self.currency_id.name,
                companies=', '.join('%s (%s)' % (c.name, c.currency_id.name) for c in other)),
        }}

    @api.depends('employee_id', 'date_from', 'date_to')
    def _compute_name(self):
        for target in self:
            if not (target.employee_id and target.date_from and target.date_to):
                target.name = False
                continue
            target.name = self.env._(
                "%(salesperson)s: %(start)s - %(end)s",
                salesperson=target.employee_id.name,
                start=format_date(self.env, target.date_from, date_format='MMM y'),
                end=format_date(self.env, target.date_to, date_format='MMM y'),
            )

    @api.depends('line_ids.target_amount', 'line_ids.achieved_amount')
    def _compute_amounts(self):
        for target in self:
            target.target_amount = sum(target.line_ids.mapped('target_amount'))
            target.achieved_amount = sum(target.line_ids.mapped('achieved_amount'))
            target.balance_amount = target.target_amount - target.achieved_amount
            target.achievement_rate = (
                target.achieved_amount / target.target_amount * 100 if target.target_amount else 0.0
            )

    @api.depends('basis')
    def _compute_salesperson_field_missing(self):
        found = {
            basis: bool(self._get_salesperson_field(model_name))
            for basis, model_name in BASIS_MODELS.items()
        }
        for target in self:
            target.salesperson_field_missing = bool(target.basis) and not found[target.basis]

    @api.constrains('employee_id', 'company_ids', 'basis', 'date_from', 'date_to')
    def _check_overlap(self):
        for target in self:
            overlap = self.sudo().search_count([
                ('id', '!=', target.id),
                ('employee_id', '=', target.employee_id.id),
                ('company_ids', 'in', target.company_ids.ids),
                ('basis', '=', target.basis),
                ('date_from', '<=', target.date_to),
                ('date_to', '>=', target.date_from),
            ], limit=1)
            if overlap:
                raise ValidationError(self.env._(
                    "%(salesperson)s already has a target on %(basis)s overlapping %(start)s - %(end)s.",
                    salesperson=target.employee_id.name,
                    basis=dict(self._fields['basis']._description_selection(self.env))[target.basis],
                    start=format_date(self.env, target.date_from),
                    end=format_date(self.env, target.date_to),
                ))

    @api.model
    def default_get(self, fields_list):
        """A new target opens with its periods already built for the default
        dates and frequency, whatever set them: code default, a saved default
        or a ``default_*`` key in the context."""
        res = super().default_get(fields_list)
        if 'line_ids' in fields_list and not res.get('line_ids') \
                and res.get('date_from') and res.get('date_to') and res.get('period_type'):
            draft = self.new({
                'date_from': res['date_from'],
                'date_to': res['date_to'],
                'period_type': res['period_type'],
                'period_target': res.get('period_target') or 0.0,
                'company_ids': res.get('company_ids') or [Command.set(self.env.company.ids)],
            })
            if draft.date_from <= draft.date_to:
                # creation commands only: there is nothing to clear on a new record
                res['line_ids'] = [
                    Command.create(dict(cmd[2],
                                        date_from=fields.Date.to_string(cmd[2]['date_from']),
                                        date_to=fields.Date.to_string(cmd[2]['date_to'])))
                    for cmd in draft._prepare_line_commands() if cmd[0] == Command.CREATE
                ]
        return res

    @api.onchange('date_from', 'date_to', 'period_type')
    def _onchange_periods(self):
        if self.date_from and self.date_to and self.date_from <= self.date_to:
            self.line_ids = self._prepare_line_commands()

    @api.onchange('period_target')
    def _onchange_period_target(self):
        for line in self.line_ids:
            line.target_amount = self.period_target

    @api.model_create_multi
    def create(self, vals_list):
        targets = super().create(vals_list)
        targets.filtered(lambda target: not target.line_ids).action_generate_periods()
        return targets

    def write(self, vals):
        if LOCKED_FIELDS & vals.keys() and any(
                target.state == 'confirmed' for target in self
        ):
            raise UserError(self.env._(
                "Reset the target to draft before changing its salesperson, "
                "companies, basis, currency or dates."
            ))
        res = super().write(vals)

        if {'date_from', 'date_to', 'period_type'} & vals.keys() and 'line_ids' not in vals:
            self.action_generate_periods()
        elif {'employee_id', 'company_ids', 'basis', 'currency_id'} & vals.keys():
            self.line_ids.sudo()._refresh_achievement()

        return res

    @api.ondelete(at_uninstall=False)
    def _unlink_except_confirmed(self):
        if any(target.state == 'confirmed' for target in self):
            raise UserError(self.env._("Reset the target to draft before deleting it."))

    def action_generate_periods(self):
        if any(target.state == 'confirmed' for target in self):
            raise UserError(self.env._("Reset the target to draft before generating its periods again."))
        for target in self:
            target.line_ids = target._prepare_line_commands()

    def action_confirm(self):
        if any(not target.line_ids for target in self):
            raise UserError(self.env._("Generate the periods of the target before confirming it."))
        empty = self.filtered(lambda target: target.currency_id.is_zero(target.target_amount))
        if empty:
            raise UserError(self.env._(
                "Set the target amounts of %s before confirming: a target of 0 cannot be measured.",
                ', '.join(empty.mapped('display_name'))))
        self.write({'state': 'confirmed'})

    def action_draft(self):
        self.write({'state': 'draft'})

    def action_refresh_achievement(self):
        self.line_ids.sudo()._refresh_achievement()

    def _get_fiscal_year(self):
        company = self.env.company
        return date_utils.get_fiscal_year(
            fields.Date.context_today(self),
            day=company.fiscalyear_last_day,
            month=int(company.fiscalyear_last_month),
        )

    def _get_period_ranges(self):
        """Return the (date_from, date_to) of each period of the target."""
        self.ensure_one()
        months = PERIOD_MONTHS[self.period_type]
        ranges = []
        start = self.date_from
        while start <= self.date_to:
            end = min(start + relativedelta(months=months, days=-1), self.date_to)
            ranges.append((start, end))
            start = end + relativedelta(days=1)
            if len(ranges) > MAX_PERIODS:
                raise UserError(self.env._(
                    "A target cannot have more than %s periods: check its dates.", MAX_PERIODS,
                ))
        return ranges

    def _get_period_label(self, index, date_from, date_to):
        self.ensure_one()
        whole_months = date_from.day == 1 and date_to == date_utils.end_of(date_to, 'month')
        pattern = 'MMM y' if whole_months else 'd MMM y'
        start = format_date(self.env, date_from, date_format=pattern)
        end = format_date(self.env, date_to, date_format=pattern)
        if self.period_type == 'month' and whole_months:
            return start
        if self.period_type == 'quarter':
            if whole_months and date_from.year == date_to.year:
                start = format_date(self.env, date_from, date_format='MMM')
            span = self.env._("%(start)s - %(end)s", start=start, end=end)
            return self.env._("Q%(index)s (%(span)s)", index=index, span=span)
        return self.env._("%(start)s - %(end)s", start=start, end=end)

    def _prepare_line_commands(self):
        """Commands replacing the periods, keeping the target of the periods that remain."""
        self.ensure_one()
        amounts = {(line.date_from, line.date_to): line.target_amount for line in self.line_ids}
        commands = [Command.clear()]
        for index, (date_from, date_to) in enumerate(self._get_period_ranges(), start=1):
            commands.append(Command.create({
                'name': self._get_period_label(index, date_from, date_to),
                'date_from': date_from,
                'date_to': date_to,
                'target_amount': amounts.get((date_from, date_to), self.period_target),
            }))
        return commands

    @api.model
    def _get_salesperson_field_candidates(self, model_name):
        """Names of the stored many2one fields of ``model_name`` pointing to hr.employee."""
        return [
            name for name, field in self.env[model_name]._fields.items()
            if field.type == 'many2one' and field.comodel_name == 'hr.employee' and field.store
        ]

    @api.model
    def _get_salesperson_field(self, model_name):
        """Name of the employee salesperson field of ``model_name``.

        The field set in the Sales settings, else the only many2one to hr.employee
        of the model, else False.
        """
        field_id = self.env['ir.config_parameter'].sudo().get_int(SALESPERSON_FIELD_PARAMS[model_name])
        if field_id:
            field = self.env['ir.model.fields'].sudo().browse(field_id).exists()
            if field.model == model_name and field.name in self.env[model_name]._fields:
                return field.name
        candidates = self._get_salesperson_field_candidates(model_name)
        return candidates[0] if len(candidates) == 1 else False

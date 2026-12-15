from collections import defaultdict
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Domain

from .sale_employee_target import BASIS_MODELS


class SaleEmployeeTargetLine(models.Model):
    _name = 'sale.employee.target.line'
    _description = "Salesperson Target Period"
    _order = 'date_from, target_id, id'

    target_id = fields.Many2one(
        'sale.employee.target',
        string="Salesperson Target",
        required=True,
        index=True,
        ondelete='cascade',
    )
    name = fields.Char(string="Period", required=True)
    date_from = fields.Date(string="From", required=True)
    date_to = fields.Date(string="To", required=True)
    employee_id = fields.Many2one(related='target_id.employee_id', store=True, index=True)
    team_id = fields.Many2one(related='target_id.team_id', store=True)
    company_id = fields.Many2one(related='target_id.company_id', store=True, index=True)
    company_ids = fields.Many2many(
        related='target_id.company_ids',
        store=True,
        string="Companies",
    )
    currency_id = fields.Many2one(
        related='target_id.currency_id',
        store=True,
    )
    basis = fields.Selection(related='target_id.basis', store=True)
    state = fields.Selection(related='target_id.state', store=True)
    target_amount = fields.Monetary(string="Target")
    achieved_amount = fields.Monetary(string="Achieved", readonly=True, copy=False)
    balance_amount = fields.Monetary(string="Balance", compute='_compute_progress', store=True)
    # no aggregate: an average of rates is not the rate of the totals
    achievement_rate = fields.Float(
        string="Achievement (%)",
        compute='_compute_progress',
        store=True,
        aggregator=None,
    )

    _date_check = models.Constraint(
        'CHECK (date_from <= date_to)',
        "The start date of a period must be before its end date.",
    )

    @api.depends('target_amount', 'achieved_amount')
    def _compute_progress(self):
        for line in self:
            line.balance_amount = line.target_amount - line.achieved_amount
            line.achievement_rate = (
                line.achieved_amount / line.target_amount * 100 if line.target_amount else 0.0
            )

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        lines.sudo()._refresh_achievement()
        return lines

    def write(self, vals):
        if {'target_amount', 'date_from', 'date_to'} & vals.keys() and any(
            line.state == 'confirmed' for line in self
        ):
            raise UserError(self.env._("Reset the target to draft before changing its periods."))
        res = super().write(vals)
        if {'date_from', 'date_to'} & vals.keys():
            self.sudo()._refresh_achievement()
        return res

    @api.ondelete(at_uninstall=False)
    def _unlink_except_confirmed(self):
        if any(line.state == 'confirmed' for line in self):
            raise UserError(self.env._("Reset the target to draft before removing its periods."))

    def action_view_documents(self):
        """Open the sales orders or invoices counted in the achievement of the period."""
        self.ensure_one()
        model_name, _field_name, domain = self._get_source_domain(
            self.company_ids,
            self.basis,
            self.date_from,
            self.date_to,
            self.employee_id,
            self.employee_id.sudo().tz,
        )
        if domain is None:
            raise UserError(self.env._(
                "No employee salesperson field found on %(model)s. "
                "Set it in Sales > Configuration > Settings > Salesperson Targets.",
                model=self.env['ir.model']._get(model_name).name,
            ))
        if self.basis == 'order':
            views = [(self.env.ref('sale.view_order_tree').id, 'list'), (False, 'form')]
        else:
            views = [(self.env.ref('account.view_out_invoice_tree').id, 'list'), (False, 'form')]
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._("%(salesperson)s: %(period)s", salesperson=self.employee_id.name, period=self.name),
            'res_model': model_name,
            'views': views,
            'domain': list(domain),
            'context': {'create': False},
        }

    @api.model
    def _action_open_refreshed(self, xml_id):
        """Refresh the achievement of the started periods, then return the action ``xml_id``."""
        lines = self.search([('date_from', '<=', fields.Date.context_today(self))])
        lines.sudo()._refresh_achievement()
        return self.env['ir.actions.actions']._for_xml_id(xml_id)

    @api.model
    def _cron_refresh_achievement(self):
        self.search([('date_from', '<=', fields.Date.context_today(self))])._refresh_achievement()

    def _refresh_achievement(self):
        """Recompute the achieved amount of the periods.

        Call it with sudo: the amounts are shared by every user, so they must not
        depend on the record rules of the user who triggers the refresh.
        """
        amounts = self._get_achieved_amounts()
        for line in self:
            amount = amounts.get(line.id, 0.0)
            if line.currency_id.compare_amounts(line.achieved_amount, amount):
                line.achieved_amount = amount

    def _get_achieved_amounts(self):
        """Return {line id: achieved amount in target currency}."""
        result = {}

        periods = self.grouped(lambda line: (
            tuple(line.company_ids.ids),
            line.basis,
            line.date_from,
            line.date_to,
            line.employee_id.tz or 'UTC',
            line.currency_id,
        ))
        for (company_ids, basis, date_from, date_to, tz, target_currency), lines in periods.items():
            companies = self.env['res.company'].browse(company_ids)

            amounts = self._get_achieved_by_employee(
                companies,
                target_currency,
                basis,
                date_from,
                date_to,
                lines.employee_id,
                tz,
            )
            for line in lines:
                result[line.id] = amounts.get(line.employee_id.id, 0.0)

        return result

    @api.model
    def _get_source_domain(
            self, companies, basis, date_from, date_to, employees, tz
    ):
        model_name = BASIS_MODELS[basis]
        field_name = self.env['sale.employee.target']._get_salesperson_field(
            model_name
        )

        if not field_name:
            return model_name, field_name, None

        domain = (
                Domain('company_id', 'in', companies.ids)
                & Domain(field_name, 'in', employees.ids)
        )

        if basis == 'order':
            zone = ZoneInfo(tz or 'UTC')
            start, end = (
                datetime.combine(day, time.min, tzinfo=zone)
                .astimezone(UTC)
                .replace(tzinfo=None)
                for day in (date_from, date_to + timedelta(days=1))
            )

            domain &= Domain([
                ('state', '=', 'sale'),
                ('date_order', '>=', start),
                ('date_order', '<', end),
            ])
        else:
            domain &= Domain([
                ('state', '=', 'posted'),
                ('move_type', 'in', ('out_invoice', 'out_refund')),
                ('invoice_date', '>=', date_from),
                ('invoice_date', '<=', date_to),
            ])

        return model_name, field_name, domain

    @api.model
    def _get_achieved_by_employee(
            self, companies, target_currency, basis,
            date_from, date_to, employees, tz
    ):
        """Return achieved amounts in the target currency."""
        model_name, field_name, domain = self._get_source_domain(
            companies, basis, date_from, date_to, employees, tz,
        )

        if domain is None:
            return {}

        Source = self.env[model_name].sudo().with_context(tz=tz)
        amounts = defaultdict(float)

        if basis == 'order':
            groups = Source._read_group(
                domain,
                [field_name, 'company_id', 'currency_id', 'date_order:day'],
                ['amount_untaxed:sum'],
            )

            for employee, company, currency, day, amount in groups:
                amounts[employee.id] += currency._convert(
                    amount,
                    target_currency,
                    company,
                    fields.Date.to_date(day),
                )

        else:
            groups = Source._read_group(
                domain,
                [field_name, 'company_id', 'invoice_date:day'],
                ['amount_untaxed_signed:sum'],
            )

            for employee, company, day, amount in groups:
                amounts[employee.id] += company.currency_id._convert(
                    amount,
                    target_currency,
                    company,
                    fields.Date.to_date(day),
                )

        return amounts
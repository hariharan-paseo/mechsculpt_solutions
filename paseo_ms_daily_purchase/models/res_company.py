# -*- coding: utf-8 -*-
import re

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

DP_SEQUENCE_CODE = 'daily.purchase.company'


class ResCompany(models.Model):
    _inherit = 'res.company'

    daily_purchase_prefix = fields.Char(
        string='Daily Purchase Prefix',
        size=10,
        help="Company code used in the Daily Purchase reference: "
             "DP-<PREFIX>-<YY>-<00001>. Example: MS gives DP-MS-26-00001.",
    )

    @api.constrains('daily_purchase_prefix')
    def _check_daily_purchase_prefix(self):
        for company in self.filtered('daily_purchase_prefix'):
            prefix = company.daily_purchase_prefix
            if not re.fullmatch(r'[A-Za-z0-9]+', prefix):
                raise ValidationError(_(
                    "Daily Purchase Prefix '%(prefix)s' may only contain letters and digits.",
                    prefix=prefix,
                ))
            duplicate = self.sudo().search([
                ('id', '!=', company.id),
                ('daily_purchase_prefix', '=ilike', prefix),
            ], limit=1)
            if duplicate:
                raise ValidationError(_(
                    "Daily Purchase Prefix '%(prefix)s' is already used by %(company)s.",
                    prefix=prefix, company=duplicate.name,
                ))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('daily_purchase_prefix'):
                vals['daily_purchase_prefix'] = vals['daily_purchase_prefix'].strip().upper()
        return super().create(vals_list)

    def write(self, vals):
        if vals.get('daily_purchase_prefix'):
            vals['daily_purchase_prefix'] = vals['daily_purchase_prefix'].strip().upper()
        return super().write(vals)

    def _get_daily_purchase_sequence(self):
        """Running-number sequence of this company (created on first use).

        The sequence only produces the 5-digit number; the reference itself
        (DP-<PREFIX>-<YY>-<NUMBER>) is built in daily.purchase, so a change of
        the company prefix applies to the next document straight away.
        """
        self.ensure_one()
        Sequence = self.env['ir.sequence'].sudo()
        sequence = Sequence.search([
            ('code', '=', DP_SEQUENCE_CODE),
            ('company_id', '=', self.id),
        ], limit=1)
        if not sequence:
            sequence = Sequence.create({
                'name': _("Daily Purchase - %(company)s", company=self.name),
                'code': DP_SEQUENCE_CODE,
                'company_id': self.id,
                'prefix': False,
                'padding': 5,
                'number_next': 1,
                'number_increment': 1,
                'implementation': 'standard',
            })
        return sequence

# -*- coding: utf-8 -*-
# Part of Paseo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models, api
from markupsafe import escape
import re
from lxml import html as lxml_html
from markupsafe import Markup
from odoo import models

INLINE_KEEP = {'b', 'strong', 'i', 'em', 'u', 'br'}
BLOCK_TAGS = {'p', 'div', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}

class SaleOrder(models.Model):
    _inherit = 'sale.order'

    attender= fields.Char(string='Contact Person')
    product_id = fields.Many2one('product.product',string='Product Name')
    job_number = fields.Char(string='Job Number (Legacy)', copy=False, readonly=True, index=True)
    customer_po_number = fields.Char(string='Customer PO Number', copy=False, readonly=True, tracking=True)

    def action_open_customer_po_wizard(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Customer PO Number',
            'res_model': 'sale.customer.po.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': dict(
                self.env.context,
                default_order_id=self.id,
                default_customer_po_number=self.customer_po_number or 'To be confirm in mail',
            ),
        }


    def _prepare_invoice(self):
        invoice_vals = super()._prepare_invoice()
        invoice_vals.update({
            "attender": self.attender if self.attender else False,
            "product_id": self.product_id.id if self.product_id.id else False,
            "job_number": self.job_number,
            "narration":self.note
        })
        return invoice_vals

    def action_confirm(self):
        res = super().action_confirm()
        for order in self:
            # if not order.job_number:
            #     order.job_number = self.env['ir.sequence'].next_by_code('sale.order.job.number') or '/'
            if order.picking_ids:
                order.picking_ids.write({
                    'attender': order.attender,
                    'product_id': order.product_id.id,
                    'job_number': order.job_number,
                })
            for line in order.order_line:
                line.move_ids.write({
                    'product_description': line.product_description,
                })
        return res  



class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    product_description = fields.Html(string="Product Description")

    @api.onchange('product_id', 'product_template_id')
    def onchange_product_description(self):
        for rec in self:
            product = rec.product_id or rec.product_template_id
            rec.product_description = escape(product.description_sale or '') if product else False

    def _prepare_invoice_line(self, **optional_values):
        line_vals = super()._prepare_invoice_line(**optional_values)
        line_vals["product_description"] = self.product_description
        return line_vals        

    def _get_description_plain_html(self):
        self.ensure_one()
        raw = self.product_description
        if not raw:
            return Markup('')

        root = lxml_html.fragment_fromstring(raw, create_parent='div')
        lines = []

        def clean_inline(el):
            clone = lxml_html.fromstring(lxml_html.tostring(el))
            clone.attrib.clear()
            for child in clone.iter():
                if child is clone:
                    continue
                child.attrib.clear()
                if child.tag not in INLINE_KEEP:
                    child.drop_tag()
            tag = clone.tag
            html_out = lxml_html.tostring(clone, encoding='unicode')
            prefix, suffix = '<%s>' % tag, '</%s>' % tag
            if html_out.startswith(prefix) and html_out.endswith(suffix):
                html_out = html_out[len(prefix):-len(suffix)]
            return html_out.strip()

        def walk(el):
            for child in el:
                tag = child.tag
                if tag == 'ol':
                    n = 1
                    for li in child.findall('li'):
                        text = clean_inline(li)
                        if text:
                            lines.append('%d. %s' % (n, text))
                        n += 1
                elif tag == 'ul':
                    for li in child.findall('li'):
                        text = clean_inline(li)
                        if text:
                            lines.append('\u2022 %s' % text)
                elif tag in BLOCK_TAGS:
                    text = clean_inline(child)
                    if text:
                        lines.append(text)
                    walk(child)
                else:
                    walk(child)

        walk(root)
        return Markup('<br/>'.join(lines))

    

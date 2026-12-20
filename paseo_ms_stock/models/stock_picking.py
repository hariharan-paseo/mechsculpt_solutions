# -*- coding: utf-8 -*-
# Part of Paseo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models, api, _

from lxml import html as lxml_html
from markupsafe import Markup
from odoo import models
from odoo.exceptions import UserError

INLINE_KEEP = {'b', 'strong', 'i', 'em', 'u', 'br'}
BLOCK_TAGS = {'p', 'div', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}

class Stockpicking(models.Model):
    _inherit = 'stock.picking'

    attender= fields.Char(string='Contact Person')
    product_id = fields.Many2one('product.product',string='Product Name')
    job_number = fields.Char(string='Job Number (Legacy)', copy=False, readonly=True, index=True)
    po_number = fields.Char(string='PO Number', copy=False, index=True)


    def action_send_delivery_email(self):
        """Open the mail composer preloaded with the delivery slip template.

        Mirrors what sale.order does for quotations: the template carries the
        subject, body and recipient, and its report_template_ids make Odoo
        render and attach the delivery slip PDF when the composer opens.
        """
        self.ensure_one()

        if not self.partner_id:
            raise UserError(
                _("Set a contact on this transfer before sending it by email."))

        template = self.env.ref(
            'paseo_ms_stock.email_template_delivery_slip',
            raise_if_not_found=False)

        ctx = {
            'default_model': 'stock.picking',
            'default_res_ids': self.ids,
            'default_composition_mode': 'comment',
            'default_email_layout_xmlid': 'mail.mail_notification_layout_with_responsible_signature',
            'force_email': True,
        }
        if template:
            ctx['default_template_id'] = template.id

        return {
            'name': _("Send Delivery Slip"),
            'type': 'ir.actions.act_window',
            'res_model': 'mail.compose.message',
            'view_mode': 'form',
            'views': [(False, 'form')],
            'target': 'new',
            'context': ctx,
        }
   
class stockmove(models.Model):
    _inherit = 'stock.move'
    
    product_description = fields.Html(string="Description")

    @api.onchange('product_id', 'product_template_id')
    def onchange_product_description(self):
        for rec in self:
            product = rec.product_id or rec.product_template_id
            rec.product_description = (product.description_sale or '') if product else False


    def get_description_plain_html(self):
        """Flatten product_description's rich HTML into plain lines.
        Keeps bold/italic/underline and turns <ol>/<ul> into manually
        numbered/bulleted plain text. Strips every other tag/attribute."""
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

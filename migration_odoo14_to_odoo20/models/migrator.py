"""Engine: brings one Odoo 14 record (and what hangs on it) into Odoo 20.

No duplicates, in this order:
 1. mig14.map   - the Odoo 14 record was already handled (shared by all companies of the same source)
 2. same name   - a record with the same name / number already exists in Odoo 20: linked, not created
 3. otherwise   - created
"""
import base64
import hashlib
import logging
import re
import traceback

from odoo import _
from odoo.exceptions import UserError
from odoo.tools import plaintext2html
from odoo.tools.binary import BinaryBytes

from .client import RemoteClient, rid, rids

_logger = logging.getLogger(__name__)

PARTNER_FIELDS = ['name', 'display_name', 'is_company', 'type', 'parent_id', 'street', 'street2', 'city', 'zip',
                  'state_id', 'country_id', 'phone', 'mobile', 'email', 'website', 'vat', 'ref', 'function',
                  'comment', 'active', 'barcode', 'company_registry', 'customer_rank', 'supplier_rank', 'lang',
                  'user_id', 'category_id', 'company_id', 'property_payment_term_id', 'image_1920']
TMPL_FIELDS = ['name', 'active', 'type', 'default_code', 'barcode', 'list_price', 'standard_price', 'sale_ok',
               'purchase_ok', 'description_sale', 'description', 'weight', 'volume', 'categ_id', 'uom_id',
               'taxes_id', 'supplier_taxes_id', 'company_id', 'invoice_policy', 'image_1920',
               'attribute_line_ids', 'product_variant_ids']
VARIANT_FIELDS = ['product_tmpl_id', 'default_code', 'barcode', 'standard_price', 'active',
                  'product_template_attribute_value_ids']
SO_FIELDS = ['name', 'state', 'date_order', 'validity_date', 'partner_id', 'partner_invoice_id',
             'partner_shipping_id', 'user_id', 'payment_term_id', 'pricelist_id', 'warehouse_id',
             'client_order_ref', 'origin', 'note', 'currency_id', 'order_line', 'invoice_ids', 'picking_ids',
             'invoice_status', 'commitment_date', 'amount_total']
SOL_FIELDS = ['sequence', 'display_type', 'name', 'product_id', 'product_uom_qty', 'product_uom', 'price_unit',
              'discount', 'tax_id', 'qty_delivered', 'order_id']
PICK_FIELDS = ['name', 'state', 'partner_id', 'scheduled_date', 'date_done', 'date_deadline', 'origin', 'note',
               'picking_type_code', 'move_lines', 'sale_id', 'company_id']
MOVE_FIELDS = ['name', 'description_picking', 'product_id', 'product_uom_qty', 'quantity_done', 'product_uom',
               'state', 'sale_line_id', 'date']
INV_FIELDS = ['name', 'move_type', 'state', 'partner_id', 'invoice_date', 'invoice_date_due', 'date', 'ref',
              'payment_reference', 'invoice_origin', 'invoice_payment_term_id', 'journal_id', 'currency_id',
              'invoice_user_id', 'narration', 'invoice_line_ids', 'payment_state', 'amount_total', 'company_id']
AML_FIELDS = ['sequence', 'display_type', 'name', 'product_id', 'quantity', 'price_unit', 'discount',
              'tax_ids', 'product_uom_id', 'account_id', 'sale_line_ids']
PAY_FIELDS = ['name', 'amount', 'date', 'payment_type', 'partner_type', 'partner_id', 'journal_id',
              'currency_id', 'ref', 'state', 'company_id', 'reconciled_invoice_ids', 'reconciled_bill_ids']
CTX = {'tracking_disable': True, 'mail_create_nolog': True, 'mail_create_nosubscribe': True,
       'mail_notrack': True, 'mail_auto_subscribe_no_notify': True, 'no_vat_validation': True,
       'no_reset_password': True}


def norm(text):
    return ' '.join((text or '').split()).casefold()


def where(exc):
    """' [file:line]' of a programming error, to locate faulty custom code. Empty for normal Odoo messages."""
    if isinstance(exc, UserError) or not exc.__traceback__:
        return ''
    frame = traceback.extract_tb(exc.__traceback__)[-1]
    return ' [%s:%s]' % (frame.filename, frame.lineno)


def like(text):
    text = (text or '').strip()
    return text.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


class Migrator:

    def __init__(self, env, cfg):
        self.env = env
        self.cfg = cfg
        self.company = cfg.company_id
        self.rcid = cfg.remote_company_id.remote_id
        others = [c.remote_id for c in cfg.remote_company_ids if c.remote_id != self.rcid]
        secret = cfg.sudo().api_key
        self.rc = RemoteClient(cfg.url, cfg.database, cfg.username, secret, [self.rcid] + others)
        self.source = cfg.source_key()
        self.Map = env['mig14.map'].sudo()
        self.reset()

    def reset(self):
        self.cache, self.memo = {}, {}
        self.notes, self.created, self.warnings, self.last_name = [], 0, 0, ''

    # ------------------------------------------------------------------ helpers
    def model(self, name):
        return self.env[name].with_context(active_test=False)

    def lf(self, model, *cands):
        return next((c for c in cands if c in self.env[model]._fields), None)

    def keep(self, model, vals):
        """Drop keys that do not exist on the Odoo 20 model."""
        fields_ = self.env[model]._fields
        return {k: v for k, v in vals.items() if k in fields_}

    def note(self, msg):
        if msg not in self.notes:
            self.notes.append(msg)

    def warn(self, msg):
        self.warnings += 1
        self.note('WARNING: %s' % msg)

    def new(self, msg):
        self.created += 1
        self.note(msg)

    def safe(self, label, fn, *args):
        try:
            with self.env.cr.savepoint():
                return fn(*args)
        except Exception as exc:  # noqa
            self.cache, self.memo = {}, {}
            _logger.warning('Migration step %s failed', label, exc_info=True)
            self.warn(_('%(l)s not migrated: %(e)s%(w)s', l=label, e=exc, w=where(exc)))

    def _memo(self, key, fn):
        if key not in self.memo:
            self.memo[key] = fn()
        return self.memo[key]

    def _map_row(self, rmodel, remote_id):
        return self.Map.search([('source', '=', self.source), ('remote_model', '=', rmodel),
                                ('remote_id', '=', remote_id)], limit=1)

    def mapped(self, rmodel, remote_id):
        key = (rmodel, remote_id)
        rec = self.cache.get(key)
        if rec is not None and rec.exists():
            return rec
        row = self._map_row(rmodel, remote_id)
        if not row:
            return None
        rec = self.model(row.local_model).browse(row.local_id).exists()
        if not rec:
            row.unlink()
            return None
        if row.local_model in ('sale.order', 'stock.picking', 'account.move', 'account.payment') \
                and rec.sudo().company_id != self.company:
            self.warn(_('%(r)s was already migrated into company %(c)s, not %(s)s: check this setup\'s companies.',
                        r=rec.sudo().display_name, c=rec.sudo().company_id.name, s=self.company.name))
        self.cache[key] = rec
        return rec

    def link(self, rmodel, remote_id, rec, adopted=False):
        if not self._map_row(rmodel, remote_id):
            self.Map.create({'source': self.source, 'remote_model': rmodel, 'remote_id': remote_id,
                             'local_model': rec._name, 'local_id': rec.id, 'adopted': adopted})
        self.cache[(rmodel, remote_id)] = rec

    def sql(self, query, params):
        self.env.flush_all()
        self.env.cr.execute(query, params)
        self.env.invalidate_all()

    def company_domain(self):
        return ['|', ('company_id', '=', False), ('company_id', '=', self.company.id)]

    # ------------------------------------------------------------- master data
    def country(self, remote_id):
        def f():
            code = self.rc.read_one('res.country', remote_id, ['code'])['code']
            return self.env['res.country'].search([('code', '=', code)], limit=1)
        return self._memo(('country', remote_id), f) if remote_id else self.env['res.country']

    def state(self, remote_id):
        def f():
            d = self.rc.read_one('res.country.state', remote_id, ['code', 'country_id'])
            country = self.country(rid(d['country_id']))
            return self.env['res.country.state'].search(
                [('code', '=', d['code']), ('country_id', '=', country.id)], limit=1)
        return self._memo(('state', remote_id), f) if remote_id else self.env['res.country.state']

    def currency(self, remote_id):
        def f():
            name = self.rc.read_one('res.currency', remote_id, ['name'])['name']
            cur = self.model('res.currency').search([('name', '=', name)], limit=1)
            if not cur:
                raise UserError(_('Currency %s does not exist in Odoo 20.', name))
            if not cur.active:
                cur.sudo().active = True
            return cur
        return self._memo(('currency', remote_id), f)

    def categ(self, remote_id):
        def f():
            full = self.rc.read_one('product.category', remote_id, ['complete_name'])['complete_name']
            Cat = self.env['product.category']
            parent = Cat
            for part in [p.strip() for p in full.split(' / ')]:
                cat = Cat.search([('name', '=ilike', like(part)), ('parent_id', '=', parent.id or False)], limit=1)
                parent = cat or Cat.create({'name': part, 'parent_id': parent.id or False})
            return parent
        return self._memo(('categ', remote_id), f)

    def uom(self, remote_id):
        def f():
            U = self.model('uom.uom')
            d = self.rc.read_one('uom.uom', remote_id, ['name', 'factor', 'uom_type', 'category_id'])
            found = U.search([('name', '=ilike', like(d['name']))], limit=1)
            if found:
                if not found.active:
                    found.sudo().active = True
                return found
            vals = {'name': d['name']}
            if d.get('uom_type') != 'reference' and d.get('factor'):
                ref = self.rc.search('uom.uom', [('category_id', '=', rid(d['category_id'])),
                                                 ('uom_type', '=', 'reference')])
                if ref and ref[0] != remote_id:
                    vals['relative_uom_id'] = self.uom(ref[0]).id
                    vals['relative_factor'] = 1.0 / d['factor']
            found = U.create(vals)
            self.note(_('Unit of measure created: %s (check its ratio)', found.name))
            return found
        return self._memo(('uom', remote_id), f)

    def tax(self, remote_id):
        def f():
            d = self.rc.read_one('account.tax', remote_id, ['name', 'type_tax_use', 'amount', 'amount_type',
                                                            'price_include', 'include_base_amount',
                                                            'children_tax_ids'])
            T = self.model('account.tax')
            base = [('company_id', '=', self.company.id), ('type_tax_use', '=', d['type_tax_use']),
                    ('amount_type', '=', d['amount_type'])]
            if d['amount_type'] != 'group':
                base.append(('amount', '=', d['amount']))
            tax = T.search(base + [('name', '=ilike', like(d['name']))], limit=1)
            if not tax and d['amount_type'] != 'group':
                same = T.search(base + [('active', '=', True)]).filtered(
                    lambda t: t.price_include == bool(d.get('price_include')))
                if len(same) == 1:
                    tax = same
                    self.note(_('Tax %(a)s mapped to %(b)s', a=d['name'], b=same.name))
            if tax:
                return tax
            vals = {'name': d['name'], 'type_tax_use': d['type_tax_use'], 'amount': d['amount'],
                    'amount_type': d['amount_type'], 'company_id': self.company.id,
                    'include_base_amount': d.get('include_base_amount')}
            if d.get('price_include'):
                vals['price_include_override'] = 'tax_included'
            if d['amount_type'] == 'group':
                vals['children_tax_ids'] = [(6, 0, [self.tax(i).id for i in rids(d['children_tax_ids'])])]
            tax = T.create(self.keep('account.tax', vals))
            self.warn(_('Tax created: %s - set its accounts in Odoo 20', tax.name))
            return tax
        return self._memo(('tax', remote_id), f)

    def taxes(self, remote_ids):
        return [self.tax(i).id for i in rids(remote_ids)]

    def payment_term(self, remote_id):
        def f():
            d = self.rc.read_one('account.payment.term', remote_id, ['name', 'line_ids'])
            T = self.model('account.payment.term')
            term = T.search([('name', '=ilike', like(d['name']))] + self.company_domain(), limit=1)
            if term:
                return term
            lines = self.rc.read('account.payment.term.line', rids(d['line_ids']),
                                 ['value', 'value_amount', 'days', 'option', 'sequence'])
            lines.sort(key=lambda l: (l['value'] == 'balance', l.get('sequence') or 0, l['id']))
            used, commands = 0.0, []
            for l in lines:
                value, amount = l['value'], l.get('value_amount') or 0.0
                if value == 'balance':
                    value, amount = 'percent', 100.0 - used
                elif value == 'percent':
                    used += amount
                delay = {'day_after_invoice_date': 'days_after',
                         'after_invoice_month': 'days_after_end_of_month'}.get(l.get('option'),
                                                                              'days_after_end_of_next_month')
                commands.append((0, 0, {'value': value, 'value_amount': amount,
                                        'nb_days': l.get('days') or 0, 'delay_type': delay}))
            vals = {'name': d['name'], 'company_id': self.company.id}
            if commands:
                vals['line_ids'] = [(5, 0, 0)] + commands
            term = T.create(vals)
            self.note(_('Payment term created: %s (please verify its lines)', term.name))
            return term
        return self._memo(('term', remote_id), f)

    def user(self, remote_id):
        def f():
            d = self.rc.read_one('res.users', remote_id, ['login', 'name', 'email'])
            U = self.model('res.users').sudo()
            user = U.search([('login', '=ilike', like(d['login']))], limit=1)
            if not user and d.get('email'):
                user = U.search([('email', '=ilike', like(d['email']))], limit=1)
            if not user:
                user = U.search([('name', '=ilike', like(d['name']))], limit=1)
            if not user and self.cfg.create_users:
                user = U.create({'name': d['name'], 'login': d['login'], 'email': d.get('email') or False,
                                 'company_id': self.company.id, 'company_ids': [(6, 0, [self.company.id])]})
                user.write({'active': False})
                self.note(_('User created archived: %s', user.name))
            elif user and self.company not in user.company_ids and user.active:
                user.write({'company_ids': [(4, self.company.id)]})
            return user
        return self._memo(('user', remote_id), f)

    def pricelist(self, remote_id):
        def f():
            d = self.rc.read_one('product.pricelist', remote_id, ['name', 'currency_id'])
            P = self.model('product.pricelist')
            found = P.search([('name', '=ilike', like(d['name']))] + self.company_domain(), limit=1)
            if found:
                return found
            vals = {'name': d['name'], 'company_id': self.company.id}
            if d.get('currency_id'):
                vals['currency_id'] = self.currency(rid(d['currency_id'])).id
            found = P.create(vals)
            self.note(_('Pricelist created: %s (price rules not copied)', found.name))
            return found
        return self._memo(('pricelist', remote_id), f)

    def warehouse(self, remote_id):
        def f():
            W = self.env['stock.warehouse']
            mine = [('company_id', '=', self.company.id)]
            if remote_id:
                d = self.rc.read_one('stock.warehouse', remote_id, ['name', 'code'])
                found = (W.search(mine + [('name', '=ilike', like(d['name']))], limit=1)
                         or W.search(mine + [('code', '=', d['code'])], limit=1))
                if found:
                    return found
            return W.search(mine, limit=1)
        return self._memo(('warehouse', remote_id), f)

    def journal(self, remote_id):
        def f():
            d = self.rc.read_one('account.journal', remote_id, ['name', 'code', 'type'])
            J = self.env['account.journal']
            dom = [('company_id', '=', self.company.id), ('type', '=', d['type'])]
            found = (J.search(dom + [('code', '=', d['code'])], limit=1)
                     or J.search(dom + [('name', '=ilike', like(d['name']))], limit=1)
                     or J.search(dom, limit=1))
            if not found:
                raise UserError(_('No %(t)s journal in Odoo 20 for %(c)s.', t=d['type'], c=self.company.name))
            return found
        return self._memo(('journal', remote_id), f)

    def account(self, remote_id):
        def f():
            code = self.rc.read_one('account.account', remote_id, ['code'])['code']
            return self.env['account.account'].search([('code', '=', code)], limit=1)
        return self._memo(('account', remote_id), f) if remote_id else self.env['account.account']

    def tags(self, remote_ids):
        Tag = self.model('res.partner.category')
        ids = []
        for d in self.rc.read('res.partner.category', rids(remote_ids), ['name']):
            tag = Tag.search([('name', '=ilike', like(d['name']))], limit=1) or Tag.create({'name': d['name']})
            ids.append(tag.id)
        return ids

    # ------------------------------------------------------------- attachments
    def attachments(self, rmodel, remote_id, rec):
        if not self.cfg.copy_attachments or not rec:
            return
        ids = self.rc.search('ir.attachment', [('res_model', '=', rmodel), ('res_id', '=', remote_id),
                                               ('type', '=', 'binary')])
        limit = (self.cfg.attachment_max_mb or 25) * 1024 * 1024
        Att = self.env['ir.attachment']
        for a in self.rc.read('ir.attachment', ids, ['name', 'mimetype', 'file_size', 'description']):
            if self._file_done(a['id'], rec):
                continue
            if (a.get('file_size') or 0) > limit:
                self.warn(_('File %(f)s skipped: larger than %(m)s MB', f=a['name'], m=self.cfg.attachment_max_mb))
                continue
            datas = self.rc.read_one('ir.attachment', a['id'], ['datas']).get('datas') or ''
            if not datas and a.get('file_size'):
                self.warn(_('File %s has no content in Odoo 14 (check the filestore).', a['name']))
                continue
            content = base64.b64decode(datas)
            same = Att.search([('res_model', '=', rec._name), ('res_id', '=', rec.id), ('res_field', '=', False),
                               ('name', '=', a['name']),
                               ('checksum', '=', hashlib.sha1(content).hexdigest())])
            same = same.filtered(lambda x: not set(self._file_owners(x.id)) - {a['id']})[:1]
            if not same:
                same = Att.create({'name': a['name'], 'raw': BinaryBytes(content), 'type': 'binary',
                                   'mimetype': a.get('mimetype') or False,
                                   'description': a.get('description') or False,
                                   'res_model': rec._name, 'res_id': rec.id})
                self.new(_('File attached: %s', a['name']))
            row = self._map_row('ir.attachment', a['id'])
            if row:
                row.local_id = same.id
            self.link('ir.attachment', a['id'], same)

    def _file_owners(self, att_id):
        return self.Map.search([('source', '=', self.source), ('remote_model', '=', 'ir.attachment'),
                                ('local_id', '=', att_id)]).mapped('remote_id')

    def _file_done(self, remote_att_id, rec):
        att = self.mapped('ir.attachment', remote_att_id)
        if not att or att.sudo().res_model != rec._name or att.sudo().res_id != rec.id:
            return False
        return remote_att_id == min(self._file_owners(att.id))

    def docs(self, rmodel, remote_id, rec):
        self.safe(_('Attachments of %s', rec.display_name), self.attachments, rmodel, remote_id, rec)

    # ---------------------------------------------------------------- contacts
    def _match_partner(self, d, parent):
        P = self.model('res.partner')
        name = (d.get('name') or '').strip()
        dom = self.company_domain()
        if not name:   # unnamed delivery / invoice address under a company
            if not parent:
                return P
            return P.search(dom + [('parent_id', '=', parent.id), ('type', '=', d.get('type')),
                                   ('street', '=', d.get('street') or False)], limit=1)
        cands = P.search(dom + [('name', '=ilike', like(name))], order='id')
        if parent:
            return cands.filtered(lambda p: p.parent_id == parent)[:1]
        top = cands.filtered(lambda p: not p.parent_id) or cands
        return (top.filtered(lambda p: p.is_company == bool(d.get('is_company'))) or top)[:1]

    def partner(self, remote_id, depth=0):
        if not remote_id:
            return self.env['res.partner']
        hit = self.mapped('res.partner', remote_id)
        if hit:
            return hit
        d = self.rc.read_one('res.partner', remote_id, PARTNER_FIELDS)
        parent = self.partner(rid(d.get('parent_id')), depth + 1) if rid(d.get('parent_id')) and depth < 5 \
            else self.env['res.partner']
        rec = self._match_partner(d, parent)
        if rec:
            self.note(_('Contact already exists: %s', rec.display_name))
            if d.get('image_1920') and not rec.image_1920:
                rec.image_1920 = d['image_1920']
        else:
            vals = {k: d[k] for k in ('name', 'is_company', 'type', 'street', 'street2', 'city', 'zip', 'phone',
                                      'mobile', 'email', 'website', 'vat', 'ref', 'function', 'active',
                                      'company_registry', 'customer_rank', 'supplier_rank', 'image_1920') if k in d}
            P = self.env['res.partner']
            if 'mobile' not in P._fields and d.get('mobile') and not d.get('phone'):
                vals['phone'] = d['mobile']
            if vals.get('type') not in dict(P._fields['type'].selection):
                vals['type'] = 'other'
            comment = d.get('comment') or ''
            if 'mobile' not in P._fields and d.get('mobile') and d.get('phone'):
                comment = '%s\nMobile: %s' % (comment, d['mobile'])
            if comment:
                vals['comment'] = plaintext2html(comment)
            vals['company_id'] = self.company.id if rid(d.get('company_id')) else False
            vals['parent_id'] = parent.id or False
            vals['country_id'] = self.country(rid(d.get('country_id'))).id or False
            vals['state_id'] = self.state(rid(d.get('state_id'))).id or False
            if d.get('barcode') and not self.model('res.partner').search_count([('barcode', '=', d['barcode'])]):
                vals['barcode'] = d['barcode']
            if rid(d.get('user_id')):
                vals['user_id'] = self.user(rid(d['user_id'])).id or False
            if d.get('lang') and self.env['res.lang'].search_count([('code', '=', d['lang'])]):
                vals['lang'] = d['lang']
            if d.get('category_id'):
                vals['category_id'] = [(6, 0, self.tags(d['category_id']))]
            if rid(d.get('property_payment_term_id')) and 'property_payment_term_id' in P._fields:
                vals['property_payment_term_id'] = self.payment_term(rid(d['property_payment_term_id'])).id
            rec = P.create(self.keep('res.partner', vals))
            self.new(_('Contact created: %s', rec.display_name))
        self.link('res.partner', remote_id, rec)
        self.docs('res.partner', remote_id, rec)
        return rec

    # ---------------------------------------------------------------- products
    def _tmpl_vals(self, d):
        T = self.env['product.template']
        vals = {k: d[k] for k in ('name', 'default_code', 'list_price', 'standard_price', 'sale_ok', 'purchase_ok',
                                  'description_sale', 'weight', 'volume', 'invoice_policy', 'image_1920') if k in d}
        vals['type'] = 'service' if d.get('type') == 'service' else 'consu'
        if d.get('type') == 'product':
            vals['is_storable'] = True
        if d.get('description'):
            vals['description'] = plaintext2html(d['description'])
        vals['company_id'] = self.company.id if rid(d.get('company_id')) else False
        if rid(d.get('categ_id')):
            vals['categ_id'] = self.categ(rid(d['categ_id'])).id
        if rid(d.get('uom_id')):
            vals['uom_id'] = self.uom(rid(d['uom_id'])).id
        # company taxes of this company only
        for name in ('taxes_id', 'supplier_taxes_id'):
            own = [t['id'] for t in self.rc.read('account.tax', d.get(name) or [], ['company_id'])
                   if rid(t.get('company_id')) == self.rcid]
            vals[name] = [(6, 0, self.taxes(own))]
        lines = self.rc.read('product.template.attribute.line', d.get('attribute_line_ids') or [],
                             ['attribute_id', 'value_ids'])
        commands = []
        for line in lines:
            a = self.rc.read_one('product.attribute', rid(line['attribute_id']), ['name', 'create_variant'])
            A, V = self.model('product.attribute'), self.model('product.attribute.value')
            attribute = A.search([('name', '=ilike', like(a['name']))], limit=1) or A.create(
                {'name': a['name'], 'create_variant': a.get('create_variant') or 'always'})
            values = []
            for v in self.rc.read('product.attribute.value', line['value_ids'], ['name']):
                values.append((V.search([('attribute_id', '=', attribute.id), ('name', '=ilike', like(v['name']))],
                                        limit=1) or V.create({'attribute_id': attribute.id, 'name': v['name']})).id)
            commands.append((0, 0, {'attribute_id': attribute.id, 'value_ids': [(6, 0, values)]}))
        if commands:
            vals['attribute_line_ids'] = commands
        return self.keep(T._name, vals)

    def template(self, remote_id):
        hit = self.mapped('product.template', remote_id)
        if hit:
            return hit
        d = self.rc.read_one('product.template', remote_id, TMPL_FIELDS)
        T = self.model('product.template')
        rec = T.search([('name', '=ilike', like(d['name']))] + self.company_domain(), order='id', limit=1)
        if rec:
            self.note(_('Product already exists: %s', rec.display_name))
            if d.get('image_1920') and not rec.image_1920:
                rec.image_1920 = d['image_1920']
        else:
            vals = self._tmpl_vals(d)
            barcode = d.get('barcode')
            rec = self.env['product.template'].create(vals)
            if barcode and len(rec.product_variant_ids) == 1 and \
                    not self.model('product.product').search_count([('barcode', '=', barcode)]):
                rec.product_variant_id.barcode = barcode
            if d.get('active') is False:
                rec.active = False
            self.new(_('Product created: %s', rec.display_name))
        self.link('product.template', remote_id, rec)
        self.docs('product.template', remote_id, rec)
        return rec

    def product(self, remote_id):
        if not remote_id:
            return self.env['product.product']
        hit = self.mapped('product.product', remote_id)
        if hit:
            return hit
        d = self.rc.read_one('product.product', remote_id, VARIANT_FIELDS)
        tmpl = self.template(rid(d['product_tmpl_id']))
        ptavs = self.rc.read('product.template.attribute.value',
                             d.get('product_template_attribute_value_ids') or [], ['name'])
        wanted = sorted(norm(v['name']) for v in ptavs)
        variants = tmpl.with_context(active_test=False).product_variant_ids
        rec = variants.filtered(lambda p: sorted(norm(v.name) for v in
                                                 p.product_template_attribute_value_ids) == wanted)[:1]
        if not rec and wanted:
            values = tmpl.attribute_line_ids.product_template_value_ids.filtered(lambda v: norm(v.name) in wanted)
            if len(values) == len(wanted):
                rec = tmpl._create_product_variant(values)
        if not rec:
            rec = variants[:1] or tmpl._create_product_variant(self.env['product.template.attribute.value'])
            if not rec:
                raise UserError(_('No variant available on product %s.', tmpl.display_name))
            if wanted:
                self.warn(_('Variant (%(v)s) not found on %(p)s; first variant used.',
                            v=', '.join(wanted), p=tmpl.name))
        vals = {}
        if d.get('default_code') and not rec.default_code:
            vals['default_code'] = d['default_code']
        if d.get('barcode') and not rec.barcode and \
                not self.model('product.product').search_count([('barcode', '=', d['barcode'])]):
            vals['barcode'] = d['barcode']
        if d.get('standard_price') and not rec.standard_price:
            vals['standard_price'] = d['standard_price']
        if vals:
            rec.write(vals)
        self.link('product.product', remote_id, rec)
        self.docs('product.product', remote_id, rec)
        return rec

    # ------------------------------------------------------------- sale orders
    def _foreign(self, records):
        """True when the order already had documents that this tool did not create."""
        if not records:
            return False
        ours = self.Map.search([('source', '=', self.source), ('local_model', '=', records._name),
                                ('local_id', 'in', records.ids), ('adopted', '=', False)]).mapped('local_id')
        return bool(set(records.ids) - set(ours))

    def _order_lines(self, so):
        return sorted(self.rc.read('sale.order.line', rids(so['order_line']), SOL_FIELDS),
                      key=lambda l: (l.get('sequence') or 0, l['id']))

    def order(self, remote_id):
        """Returns the Odoo 20 order, or None when the number belongs to another customer."""
        hit = self.mapped('sale.order', remote_id)
        if hit:
            return hit
        so = self.rc.read_one('sale.order', remote_id, self.with_job_field(SO_FIELDS) + list(self.extra('sale.order')))
        SO = self.model('sale.order')
        partner = self.partner(rid(so['partner_id']))
        dup = SO.search([('name', '=ilike', like(so['name'])), ('company_id', '=', self.company.id)], limit=1)
        lines = self._order_lines(so)
        if dup:
            if norm(dup.partner_id.commercial_partner_id.name) != norm(partner.commercial_partner_id.name):
                self.warn(_('Order number %(n)s exists in Odoo 20 for another customer (%(c)s); not migrated.',
                            n=so['name'], c=dup.partner_id.display_name))
                return None
            self.note(_('Sale order already exists: %s (left unchanged)', dup.name))
            self.link('sale.order', remote_id, dup, adopted=True)
            free = dup.order_line
            for l in lines:
                prod = self.product(rid(l['product_id'])) if l.get('product_id') else self.env['product.product']
                match = free.filtered(lambda x: (x.product_id == prod if prod else norm(x.name) == norm(l['name'])))[:1]
                if match:
                    self.link('sale.order.line', l['id'], match, adopted=True)
                    free -= match
            return dup
        vals = {'name': so['name'], 'company_id': self.company.id, 'partner_id': partner.id,
                'date_order': so.get('date_order'), 'validity_date': so.get('validity_date'),
                'client_order_ref': so.get('client_order_ref'), 'origin': so.get('origin'),
                'note': plaintext2html(so['note']) if so.get('note') else False,
                'commitment_date': so.get('commitment_date')}
        for f in ('partner_invoice_id', 'partner_shipping_id'):
            if rid(so.get(f)):
                vals[f] = self.partner(rid(so[f])).id
        if rid(so.get('user_id')):
            vals['user_id'] = self.user(rid(so['user_id'])).id or False
        if rid(so.get('payment_term_id')):
            vals['payment_term_id'] = self.payment_term(rid(so['payment_term_id'])).id
        if rid(so.get('pricelist_id')):
            vals['pricelist_id'] = self.pricelist(rid(so['pricelist_id'])).id
        wh = self.warehouse(rid(so.get('warehouse_id')))
        if wh:
            vals['warehouse_id'] = wh.id
        product_line = next((l for l in lines if l.get('product_id')), None)
        first = self.product(rid(product_line['product_id'])) if product_line else self.env['product.product']
        vals.update(self.header_vals('sale.order', self._code(so), first))
        vals.update(self.extra_vals('sale.order', so))
        vals['order_line'] = [(0, 0, self._sol_vals(l)) for l in lines]
        order = SO.create(self.keep('sale.order', vals))
        for l, rec in zip(lines, order.order_line.sorted('id')):
            self.link('sale.order.line', l['id'], rec)
            if not l.get('display_type'):   # creation may recompute these from the product / pricelist
                rec.write({'price_unit': l['price_unit'], 'discount': l['discount'],
                           'tax_ids': [(6, 0, self.taxes(l.get('tax_id')))]})
        # keep the Odoo 14 state WITHOUT confirming (no automatic delivery / invoice)
        state = {'done': 'sale'}.get(so['state'], so['state'])
        order.write(self.keep('sale.order', {'state': state, 'locked': so['state'] == 'done',
                                             'date_order': so.get('date_order')}))
        self.link('sale.order', remote_id, order)
        self.new(_('Sale order created: %(n)s (%(s)s)', n=order.name, s=order.state))
        if abs((so.get('amount_total') or 0) - order.amount_total) > 0.05:
            self.warn(_('Order total differs: Odoo 14 %(a)s, Odoo 20 %(b)s',
                        a=so.get('amount_total'), b=order.amount_total))
        return order

    def _sol_vals(self, l):
        vals = {'sequence': l.get('sequence') or 10, 'name': l.get('name') or '/',
                'display_type': l.get('display_type') or False}
        if vals['display_type']:
            return vals
        prod = self.product(rid(l.get('product_id')))
        vals.update(product_id=prod.id or False, product_uom_qty=l.get('product_uom_qty') or 0.0,
                    price_unit=l.get('price_unit') or 0.0, discount=l.get('discount') or 0.0,
                    tax_ids=[(6, 0, self.taxes(l.get('tax_id')))])
        if rid(l.get('product_uom')):
            vals['product_uom_id'] = self.uom(rid(l['product_uom'])).id
        return vals

    def sale(self, remote_id):
        """Order + its deliveries, invoices, payments and attachments."""
        order = self.order(remote_id)
        if not order:
            return None
        so = self.rc.read_one('sale.order', remote_id, self.with_job_field(SO_FIELDS))
        if not self._map_row('sale.order', remote_id).adopted:
            first = order.order_line.filtered('product_id').sorted(lambda l: (l.sequence, l.id))[:1]
            self.fill_header(order, self._code(so), first.product_id)
        if not self._map_row('sale.order', remote_id).adopted:
            self.safe(_('Order update'), self.sync_order, order, so)
        self.docs('sale.order', remote_id, order)
        for pid in sorted(so.get('picking_ids') or []):
            self.safe(_('Delivery'), self.picking, pid)
        for iid in sorted(so.get('invoice_ids') or []):
            self.safe(_('Invoice'), self.invoice, iid)
        if not self._map_row('sale.order', remote_id).adopted:
            for l in self._order_lines(so):
                rec = self.mapped('sale.order.line', l['id'])
                if rec and not l.get('display_type'):
                    self.sql('UPDATE sale_order_line SET qty_delivered=%s WHERE id=%s',
                             (l.get('qty_delivered') or 0.0, rec.id))
            if so.get('invoice_status'):
                self.sql('UPDATE sale_order SET invoice_status=%s WHERE id=%s', (so['invoice_status'], order.id))
        return order

    def sync_order(self, order, so):
        """Missing lines, prices, taxes, currency, date and status as they are in Odoo 14."""
        lines = self._order_lines(so)
        for l in lines:
            line = self.mapped('sale.order.line', l['id'])
            if not line:
                # no procurement: Odoo 14 deliveries are migrated separately
                line = self.env['sale.order.line'].with_context(skip_procurement=True).create(
                    dict(self._sol_vals(l), order_id=order.id))
                row = self._map_row('sale.order.line', l['id'])
                if row:
                    row.local_id = line.id
                self.link('sale.order.line', l['id'], line)
                self.new(_('Missing line added: %s', (l.get('name') or '/')[:40]))
            if l.get('display_type'):
                continue
            vals = {f: l.get(f) or 0.0 for f in ('price_unit', 'discount')
                    if abs(line[f] - (l.get(f) or 0.0)) > 0.0001}
            taxes = self.taxes(l.get('tax_id'))
            if set(taxes) != set(line.with_context(active_test=False).tax_ids.ids):
                vals['tax_ids'] = [(6, 0, taxes)]
            if vals:
                line.write(vals)
                self.new(_('Price / tax updated on %s', (l.get('name') or '/')[:40]))
        if rid(so.get('currency_id')):
            cur = self.currency(rid(so['currency_id']))
            if order.currency_id != cur:
                self.sql('UPDATE sale_order SET currency_id=%s WHERE id=%s', (cur.id, order.id))
                self.sql('UPDATE sale_order_line SET currency_id=%s WHERE order_id=%s', (cur.id, order.id))
                self.env.add_to_compute(order.order_line._fields['price_subtotal'], order.order_line)
                self.env.add_to_compute(order._fields['amount_total'], order)
                self.env.flush_all()
                self.new(_('Currency of %(o)s set to %(c)s', o=order.name, c=cur.name))
        if so.get('date_order') and str(order.date_order or '')[:19] != so['date_order'][:19]:
            self.sql('UPDATE sale_order SET date_order=%s WHERE id=%s', (so['date_order'], order.id))
            self.new(_('Order date of %s updated', order.name))
        state = {'done': 'sale'}.get(so['state'], so['state'])
        if order.state != state:
            self.sql('UPDATE sale_order SET state=%s, locked=%s WHERE id=%s', (state, so['state'] == 'done', order.id))
            self.new(_('Status of %(o)s set to %(s)s', o=order.name, s=state))

    # -------------------------------------------------------------- deliveries
    def picking(self, remote_id):
        hit = self.mapped('stock.picking', remote_id)
        if hit:
            self.docs('stock.picking', remote_id, hit)
            return hit
        p = self.rc.read_one('stock.picking', remote_id, PICK_FIELDS)
        P = self.model('stock.picking')
        order = self.order(rid(p['sale_id'])) if p.get('sale_id') else None
        if p.get('sale_id') and not order:
            return None
        dup = P.search([('name', '=ilike', like(p['name'])), ('company_id', '=', self.company.id)], limit=1)
        if dup:
            partner = self.partner(rid(p.get('partner_id')))
            if partner and dup.partner_id and \
                    partner.commercial_partner_id != dup.partner_id.commercial_partner_id:
                self.warn(_('Delivery number %(n)s exists in Odoo 20 for another customer; not migrated.',
                            n=p['name']))
                return None
            self.link('stock.picking', remote_id, dup, adopted=True)
            self.note(_('Delivery already exists: %s', dup.name))
            self.docs('stock.picking', remote_id, dup)
            return dup
        if order and self._foreign(order.picking_ids):
            self.note(_('Order %s already has its own deliveries in Odoo 20; none added.', order.name))
            return None
        code = p.get('picking_type_code') or 'outgoing'
        wh = order.warehouse_id if order else self.warehouse(False)
        Type = self.env['stock.picking.type']
        dom = [('company_id', '=', self.company.id), ('code', '=', code)]
        ptype = Type.search(dom + [('warehouse_id', '=', wh.id)], limit=1) or Type.search(dom, limit=1)
        if not ptype:
            raise UserError(_('No %s operation type in Odoo 20.', code))
        stock = self.env.ref('stock.stock_location_customers')
        src = ptype.default_location_src_id or (stock if code == 'incoming' else wh.lot_stock_id)
        dest = ptype.default_location_dest_id or (wh.lot_stock_id if code == 'incoming' else stock)
        rmoves = self.rc.read('stock.move', p.get('move_lines') or [], MOVE_FIELDS)
        rmoves.sort(key=lambda m: m['id'])
        reference = self.env['stock.reference']
        if order:
            reference = order.stock_reference_ids[:1] if 'stock_reference_ids' in order._fields else reference
            if not reference:
                reference = reference.create({'name': order.name})
                if 'stock_reference_ids' in order._fields:
                    order.stock_reference_ids = [(4, reference.id)]
        uom_f = self.lf('stock.move', 'uom_id', 'product_uom')
        commands = []
        for m in rmoves:
            prod = self.product(rid(m['product_id']))
            line = self.mapped('sale.order.line', rid(m['sale_line_id'])) if m.get('sale_line_id') else None
            mv = {'name': m.get('name'), 'description_picking': m.get('description_picking') or False,
                  'product_id': prod.id, 'product_uom_qty': m.get('product_uom_qty') or 0.0,
                  uom_f: self.uom(rid(m['product_uom'])).id, 'location_id': src.id, 'location_dest_id': dest.id,
                  'company_id': self.company.id, 'sale_line_id': line.id if line else False,
                  'reference_ids': [(6, 0, reference.ids)]}
            commands.append((0, 0, self.keep('stock.move', mv)))
        partner = self.partner(rid(p.get('partner_id'))) or (order.partner_shipping_id if order else
                                                             self.env['res.partner'])
        picking = P.create(self.keep('stock.picking', {
            'name': p['name'], 'picking_type_id': ptype.id, 'origin': p.get('origin') or False,
            'partner_id': partner.id or False, 'company_id': self.company.id, 'location_id': src.id,
            'location_dest_id': dest.id, 'scheduled_date': p.get('scheduled_date'),
            'note': plaintext2html(p['note']) if p.get('note') else False, 'move_ids': commands}))
        # History only: states are set directly, so NO stock quantities are moved.
        for m, mv in zip(rmoves, picking.move_ids.sorted('id')):
            done = m['state'] == 'done'
            self.sql('UPDATE stock_move SET state=%s, quantity=%s, picked=%s, date=COALESCE(%s, date) WHERE id=%s',
                     (m['state'], m.get('quantity_done') or 0.0 if done else 0.0, done, m.get('date') or None, mv.id))
        self.sql('UPDATE stock_picking SET state=%s, date_done=%s, date_deadline=%s, scheduled_date=%s WHERE id=%s',
                 (p['state'], p.get('date_done') or None, p.get('date_deadline') or None,
                  p.get('scheduled_date') or None, picking.id))
        self.link('stock.picking', remote_id, picking)
        self.new(_('Delivery created: %(n)s (%(s)s, no stock impact)', n=picking.name, s=p['state']))
        self.docs('stock.picking', remote_id, picking)
        return picking

    # ---------------------------------------------------------------- invoices
    def invoice_types(self):
        types = ['out_invoice', 'out_refund']
        if self.cfg.include_bills:
            types += ['in_invoice', 'in_refund']
        return types

    def invoice(self, remote_id):
        move = self.mapped('account.move', remote_id)
        m = self.rc.read_one('account.move', remote_id, self.with_job_field(INV_FIELDS) + list(self.extra('account.move')))
        if m['move_type'] not in self.invoice_types():
            return None
        if not move:
            move = self._new_invoice(remote_id, m)
        else:
            own = not self._map_row('account.move', remote_id).adopted
            if own and move.state == 'cancel' and m['state'] == 'posted' and self.cfg.fix_posted:
                move.button_draft()
                self.new(_('%s is posted in Odoo 14: reopened', move.name))
            if own and move.state != 'cancel':
                self.safe(_('Tax correction'), self.fix_taxes, move, m)
            if move.state == 'draft' and m['state'] == 'posted':
                self.repair_draft(move, remote_id, m)
        if move and not self._map_row('account.move', remote_id).adopted:
            self.safe(_('Rounding'), self.match_total, move, m)
        if move:
            self.docs('account.move', remote_id, move)
            self.safe(_('Payments of %s', move.name), self._invoice_payments, remote_id, m, move)
        return move

    def _new_invoice(self, remote_id, m):
        Move = self.model('account.move')
        partner = self.partner(rid(m['partner_id']))
        name = m.get('name') if m.get('name') not in (False, '/') else False
        sale = m['move_type'].startswith('out_')
        mine = [('company_id', '=', self.company.id), ('move_type', '=', m['move_type'])]
        if name:
            dup = Move.search(mine + [('name', '=ilike', like(name))], limit=1)
        else:   # unnumbered draft: same partner, date, references and total
            dup = Move.search(mine + [('state', '=', m['state']), ('partner_id', '=', partner.id),
                                      ('invoice_date', '=', m.get('invoice_date')), ('ref', '=', m.get('ref')),
                                      ('invoice_origin', '=', m.get('invoice_origin'))]).filtered(
                lambda x: abs(x.amount_total - (m.get('amount_total') or 0)) <= 0.05)[:1]
        if dup:
            if dup.commercial_partner_id and \
                    norm(dup.commercial_partner_id.name) != norm(partner.commercial_partner_id.name):
                self.warn(_('Invoice number %(n)s exists in Odoo 20 for another partner; not migrated.', n=name))
                return None
            self.link('account.move', remote_id, dup, adopted=True)
            self.note(_('Invoice already exists: %s', dup.name or 'draft'))
            if dup.state == 'draft' and m['state'] == 'posted':
                self.repair_draft(dup, remote_id, m)
            return dup
        rlines = self.rc.read('account.move.line', m.get('invoice_line_ids') or [], self.with_job_field(AML_FIELDS))
        rlines.sort(key=lambda l: (l.get('sequence') or 0, l['id']))
        sol_ids = [i for l in rlines for i in (l.get('sale_line_ids') or [])]
        orders = self.env['sale.order']
        for d in self.rc.read('sale.order.line', sol_ids, ['order_id']):
            order = self.order(rid(d['order_id']))
            if order:
                orders |= order
        for order in orders:
            if self._foreign(order.invoice_ids):
                self.note(_('Order %s already has its own invoices in Odoo 20; none added.', order.name))
                return None
        lines = []
        for l in rlines:
            vals = {'sequence': l.get('sequence') or 10, 'name': l.get('name') or False,
                    'display_type': l.get('display_type') or 'product'}
            if vals['display_type'] == 'product':
                prod = self.product(rid(l.get('product_id')))
                vals.update(product_id=prod.id or False, quantity=l.get('quantity') or 0.0,
                            price_unit=l.get('price_unit') or 0.0, discount=l.get('discount') or 0.0,
                            tax_ids=[(6, 0, self.taxes(l.get('tax_ids')))])
                if rid(l.get('product_uom_id')):
                    vals['product_uom_id'] = self.uom(rid(l['product_uom_id'])).id
                account = self.account(rid(l.get('account_id')))
                if account and account.account_type not in ('asset_receivable', 'liability_payable'):
                    vals['account_id'] = account.id
                sols = [self.mapped('sale.order.line', i) for i in (l.get('sale_line_ids') or [])]
                sols = [s.id for s in sols if s]
                if sols and sale:
                    vals['sale_line_ids'] = [(6, 0, sols)]
            lines.append((0, 0, vals))
        vals = {'move_type': m['move_type'], 'partner_id': partner.id, 'company_id': self.company.id,
                'invoice_date': m.get('invoice_date'), 'date': m.get('date') or m.get('invoice_date'),
                'ref': m.get('ref'), 'payment_reference': m.get('payment_reference'),
                'invoice_origin': m.get('invoice_origin'), 'invoice_line_ids': lines,
                'narration': plaintext2html(m['narration']) if m.get('narration') else False,
                'journal_id': self.journal(rid(m['journal_id'])).id,
                'currency_id': self.currency(rid(m['currency_id'])).id}
        if rid(m.get('invoice_payment_term_id')):
            vals['invoice_payment_term_id'] = self.payment_term(rid(m['invoice_payment_term_id'])).id
        else:
            vals['invoice_date_due'] = m.get('invoice_date_due')
        if rid(m.get('invoice_user_id')):
            vals['invoice_user_id'] = self.user(rid(m['invoice_user_id'])).id or False
        first = next((v[2]['product_id'] for v in lines if v[2].get('product_id')), False)
        vals.update(self.header_vals('account.move', self.job_code(m, rlines),
                                     self.env['product.product'].browse(first or [])))
        vals.update(self.extra_vals('account.move', m))
        move = self.env['account.move'].create(self.keep('account.move', vals))
        if m['state'] == 'posted':
            self._post(move, name)
        else:
            if m['state'] == 'cancel':
                move.button_cancel()
            if name:
                self._rename(move, name)
        self.link('account.move', remote_id, move)
        self.new(_('Invoice created: %(n)s (%(s)s)', n=move.name or '/', s=move.state))
        if abs((m.get('amount_total') or 0) - move.amount_total) > 0.05:
            self.warn(_('Invoice %(n)s total differs: Odoo 14 %(a)s, Odoo 20 %(b)s',
                        n=name, a=m.get('amount_total'), b=move.amount_total))
        return move

    def _rename(self, move, name):
        self.sql('UPDATE account_move SET name=%s WHERE id=%s', (name, move.id))
        for fname in ('sequence_prefix', 'sequence_number'):
            self.env.add_to_compute(move._fields[fname], move)
        self.env.flush_all()

    def _post(self, move, name):
        """Post keeping the Odoo 14 number; a failure leaves the invoice in draft with a warning."""
        try:
            with self.env.cr.savepoint():
                if name:
                    move.name = name
                move.action_post()
        except Exception:  # noqa - number format refused: post first, then put the old number back
            self.env.invalidate_all()
            try:
                with self.env.cr.savepoint():
                    move.action_post()
            except Exception as exc:  # noqa
                self.env.invalidate_all()
                self.warn(_('Invoice %(n)s left in draft: %(e)s', n=name, e=exc))
        if name and move.name != name:
            self._rename(move, name)

    def fix_taxes(self, move, m):
        rlines = self.rc.read('account.move.line', m.get('invoice_line_ids') or [], AML_FIELDS)
        rlines.sort(key=lambda l: (l.get('sequence') or 0, l['id']))
        local = move.invoice_line_ids.sorted('id')
        if len(rlines) != len(local):
            return
        commands = []
        for l, line in zip(rlines, local):
            if line.display_type != 'product' or abs((l.get('quantity') or 0) - line.quantity) > 0.0001 \
                    or abs((l.get('price_unit') or 0) - line.price_unit) > 0.0001:
                continue
            want = set(self.taxes(l.get('tax_ids')))
            if want != set(line.with_context(active_test=False).tax_ids.ids):
                commands.append((1, line.id, {'tax_ids': [(6, 0, list(want))]}))
        if commands:
            self.change_move(move, {'invoice_line_ids': commands}, _('Tax'))

    def match_total(self, move, m):
        """Rounding difference up to 1.00: make the total equal to Odoo 14."""
        if m.get('state') != 'posted' or move.state == 'cancel':
            return
        diff = move.currency_id.round((m.get('amount_total') or 0.0) - move.amount_total)
        if move.currency_id.is_zero(diff) or abs(diff) > 1.0:
            return
        sign = move.direction_sign
        ids = self.rc.search('account.move.line', [('move_id', '=', m['id']), ('tax_line_id', '!=', False)])
        remote_tax = sign * sum(l['amount_currency'] for l in
                                self.rc.read('account.move.line', ids, ['amount_currency']))
        taxes = move.line_ids.filtered(lambda l: l.display_type == 'tax')
        if taxes and move.currency_id.is_zero(remote_tax - sign * sum(taxes.mapped('amount_currency')) - diff):
            line = max(taxes, key=lambda l: abs(l.amount_currency))
            vals = {'line_ids': [(1, line.id, {'amount_currency': line.amount_currency + sign * diff})]}
        else:
            vals = {'invoice_line_ids': [(0, 0, {'name': 'Rounding', 'quantity': 1.0, 'price_unit': diff,
                                                  'tax_ids': [(6, 0, [])]})]}
        self.change_move(move, vals, _('Rounding'))

    def change_move(self, move, vals, label):
        """Draft: write. Posted: only with the option, reset / write / post / reconcile in one savepoint."""
        if move.state == 'draft':
            move.write(vals)
            self.new(_('%(l)s corrected on %(m)s', l=label, m=move.name))
            return
        if not self.cfg.fix_posted:
            self.warn(_('%(l)s of %(m)s differs from Odoo 14 (posted, not changed).', l=label, m=move.name))
            return

        def open_lines():
            return move.line_ids.filtered(
                lambda l: l.account_id.account_type in ('asset_receivable', 'liability_payable'))

        name, date = move.name, move.date
        with self.env.cr.savepoint():
            lines = open_lines()
            others = (lines.matched_debit_ids.debit_move_id | lines.matched_credit_ids.credit_move_id) - lines
            others = others.filtered(lambda l: l.journal_id != self.company.currency_exchange_journal_id)
            move.button_draft()
            move.write(vals)
            move.action_post()
            if move.name != name or move.date != date:
                raise UserError(_('Posting again would change the number or date (locked period?).'))
            if others:
                (open_lines() + others).filtered(lambda l: not l.reconciled).reconcile()
        self.new(_('%(l)s corrected on posted %(m)s', l=label, m=name))

    def _invoice_payments(self, remote_id, m, move):
        if move.state != 'posted' or m.get('payment_state') not in ('paid', 'in_payment', 'partial', 'reversed'):
            return
        partials = self.rc.search('account.partial.reconcile', [
            '|', ('debit_move_id.move_id', '=', remote_id), ('credit_move_id.move_id', '=', remote_id)])
        rows = self.rc.read('account.partial.reconcile', partials, ['debit_move_id', 'credit_move_id'])
        line_ids = {rid(r[k]) for r in rows for k in ('debit_move_id', 'credit_move_id')}
        for line in self.rc.read('account.move.line', list(line_ids), ['move_id', 'payment_id']):
            if rid(line['move_id']) == remote_id:
                continue
            if line.get('payment_id'):
                pay = self.payment(rid(line['payment_id']))
                if pay:
                    self.reconcile(move, pay.move_id)
            else:   # credit note already migrated
                other = self.mapped('account.move', rid(line['move_id']))
                if other:
                    self.reconcile(move, other)

    def reconcile(self, move, other):
        if not other or move.state != 'posted' or other.state != 'posted':
            return
        lines = (move.line_ids + other.line_ids).filtered(
            lambda l: l.account_id.account_type in ('asset_receivable', 'liability_payable') and not l.reconciled)
        for account in lines.account_id:
            group = lines.filtered(lambda l: l.account_id == account)
            if len(group.move_id) == 2 and any(l.balance > 0 for l in group) and any(l.balance < 0 for l in group):
                group.reconcile()
                self.note(_('Reconciled %(a)s with %(b)s', a=move.name, b=other.name))

    # ---------------------------------------------------------------- payments
    def payment(self, remote_id):
        hit = self.mapped('account.payment', remote_id)
        if hit:
            if not hit.move_id and hit.state != 'draft' and not self._map_row('account.payment', remote_id).adopted:
                hit.action_draft()
                self._outstanding(hit)
                hit.action_post()
                self.new(_('Journal entry added to payment %s', hit.name))
            self.docs('account.payment', remote_id, hit)
            return hit
        p = self.rc.read_one('account.payment', remote_id, PAY_FIELDS)
        if p.get('state') != 'posted':
            return None
        if p['partner_type'] != 'customer' and not self.cfg.include_bills:
            return None
        partner = self.partner(rid(p.get('partner_id')))
        Pay = self.model('account.payment')
        number = p.get('name') or ''
        tag = '[%s]' % number
        dup = Pay.search([('company_id', '=', self.company.id), ('payment_type', '=', p['payment_type']),
                          '|', ('name', '=', number), ('memo', 'ilike', like(tag))], limit=1) if number else Pay
        if dup:
            if partner and dup.partner_id and partner.commercial_partner_id != dup.partner_id.commercial_partner_id:
                self.warn(_('Payment number %s exists in Odoo 20 for another partner; not migrated.', number))
                return None
            self.link('account.payment', remote_id, dup, adopted=True)
            self.note(_('Payment already exists: %s', dup.name))
            self.docs('account.payment', remote_id, dup)
            return dup
        vals = {'payment_type': p['payment_type'], 'partner_type': p['partner_type'],
                'partner_id': partner.id or False, 'amount': p['amount'], 'date': p['date'],
                'company_id': self.company.id, 'journal_id': self.journal(rid(p['journal_id'])).id,
                'currency_id': self.currency(rid(p['currency_id'])).id,
                'memo': ('%s %s' % (p.get('ref') or '', tag)).strip()}
        # force_payment_move: always create the journal entry, needed to reconcile the invoice
        ctx = {'force_payment_move': True}
        for iid in (p.get('reconciled_invoice_ids') or []) + (p.get('reconciled_bill_ids') or []):
            move = self.mapped('account.move', iid)
            if move and 'job_number_id' in move._fields and move.job_number_id:
                ctx['default_job_number_id'] = move.job_number_id.id
                break
        pay = self.env['account.payment'].with_context(**ctx).create(vals)
        self._outstanding(pay)
        pay.action_post()
        if number and number != '/':
            self.sql('UPDATE account_payment SET name=%s WHERE id=%s', (number, pay.id))
            if pay.move_id:
                self._rename(pay.move_id, number)
        self.link('account.payment', remote_id, pay)
        self.new(_('Payment created: %(n)s %(a)s', n=number, a=p['amount']))
        self.docs('account.payment', remote_id, pay)
        return pay

    def _outstanding(self, pay):
        if not pay.outstanding_account_id:
            pay.outstanding_account_id = pay._get_outstanding_account(pay.payment_type)

    def payment_with_invoices(self, remote_id):
        pay = self.payment(remote_id)
        if pay:
            p = self.rc.read_one('account.payment', remote_id, PAY_FIELDS)
            for iid in (p.get('reconciled_invoice_ids') or []) + (p.get('reconciled_bill_ids') or []):
                move = self.mapped('account.move', iid)
                if move:
                    self.safe(_('Reconciliation'), self.reconcile, move, pay.move_id)
        return pay

    # ------------------------------------------------------------ extra fields
    def extra(self, model):
        """{odoo14_field: odoo20_field} from 'x_a, x_b:other_name'."""
        csv = self.cfg.extra_order_fields if model == 'sale.order' else self.cfg.extra_invoice_fields
        out = {}
        for item in (csv or '').split(','):
            src, _sep, dst = item.strip().partition(':')
            if src:
                out[src.strip()] = (dst or src).strip()
        return out

    def extra_vals(self, model, data):
        vals = {}
        for src, dst in self.extra(model).items():
            field = self.env[model]._fields.get(dst)
            value = data.get(src)
            if not field or src not in data:
                self.warn(_('Extra field %(s)s -> %(d)s does not exist on both sides', s=src, d=dst))
                continue
            if value is False and field.type != 'boolean':
                continue
            if field.type in ('one2many', 'many2many', 'binary'):
                self.warn(_('Extra field %s has an unsupported type', src))
                continue
            if field.type == 'many2one':
                name = value[1] if isinstance(value, list) else str(value)
                Rel = self.env[field.comodel_name]
                found = Rel.search([(Rel._rec_name or 'name', '=', name)], limit=1)
                if not found and field.comodel_name == 'account.analytic.account':
                    found = self.analytic(name)
                if not found:
                    self.warn(_('Extra field %(f)s: "%(v)s" not found in Odoo 20', f=dst, v=name))
                    continue
                value = found.id
            vals[dst] = value
        return vals

    def analytic(self, name):
        Account = self.env['account.analytic.account']
        plan = self.env['account.analytic.plan'].search([], limit=1) or \
            self.env['account.analytic.plan'].create({'name': 'Default'})
        return Account.create({'name': name, 'company_id': self.company.id, 'plan_id': plan.id})

    # ------------------------------------------- job number and header product
    @property
    def job_field(self):
        return (self.cfg.job_field or '').strip()

    def with_job_field(self, names):
        return names + [self.job_field] if self.job_field else names

    def _code(self, data):
        value = data.get(self.job_field) if self.job_field else False
        if isinstance(value, (list, tuple)):
            value = value[1]
        return str(value or '').strip()

    def job_code(self, m, rlines):
        """Odoo 14 job code: invoice header, else its lines, else the sale order."""
        for data in [m] + rlines:
            if self._code(data):
                return self._code(data)
        sol_ids = [i for l in rlines for i in (l.get('sale_line_ids') or [])]
        so_ids = [rid(d['order_id']) for d in self.rc.read('sale.order.line', sol_ids, ['order_id'])]
        if not so_ids and m.get('invoice_origin'):
            so_ids = self.rc.search('sale.order', [('name', '=', m['invoice_origin']),
                                                   ('company_id', '=', self.rcid)])
        for so in self.rc.read('sale.order', so_ids, self.with_job_field([])):
            if self._code(so):
                return self._code(so)
        return ''

    def job(self, code):
        if not code:
            return self.cfg.default_job_id

        def f():
            A = self.model('account.analytic.account')
            mine = [('company_id', 'in', [False, self.company.id])]
            found = (A.search(mine + [('name', '=ilike', like(code))], limit=1)
                     or A.search(mine + [('code', '=ilike', like(code))], limit=1))
            if not found:
                found = self.analytic(code)
                self.note(_('Job number created: %s', code))
            return found
        return self._memo(('job', code.casefold()), f)

    def product_header_field(self, model):
        """Custom header field pointing to a product (configured, or the only one there is)."""
        fields_ = self.env[model]._fields
        wanted = (self.cfg.header_product_field or '').strip()
        found = [n for n, f in fields_.items() if f.type == 'many2one' and f.store and not f.related
                 and f.comodel_name in ('product.product', 'product.template')]
        if wanted:
            return wanted if wanted in found else None
        return found[0] if len(found) == 1 else None

    def header_vals(self, model, code, product):
        vals = {}
        if 'job_number_id' in self.env[model]._fields:
            job = self.job(code)
            if job:
                vals['job_number_id'] = job.id
        field = self.product_header_field(model)
        if field and product:
            template = self.env[model]._fields[field].comodel_name == 'product.template'
            vals[field] = product.product_tmpl_id.id if template else product.id
        return vals

    def fill_header(self, record, code, product):
        """Fill only what is still empty on an already migrated record."""
        vals = {k: v for k, v in self.header_vals(record._name, code, product).items() if not record[k]}
        if vals:
            record.write(vals)
            self.new(_('Job number / header product filled on %s', record.display_name))

    def repair_draft(self, move, remote_id, m):
        """Posted in Odoo 14 but still draft here (an earlier run could not post it)."""
        row = self._map_row('account.move', remote_id)
        if row.adopted and abs((m.get('amount_total') or 0) - move.amount_total) > 0.05:
            self.warn(_('Draft invoice %s already existed with another total; not posted.', move.name))
            return
        rlines = self.rc.read('account.move.line', m.get('invoice_line_ids') or [],
                              self.with_job_field(AML_FIELDS))
        rlines.sort(key=lambda l: (l.get('sequence') or 0, l['id']))
        first = move.invoice_line_ids.filtered('product_id').sorted(lambda l: (l.sequence, l.id))[:1]
        self.fill_header(move, self.job_code(m, rlines), first.product_id)
        name = m.get('name') if m.get('name') not in (False, '/') else False
        self._post(move, name)
        if move.state == 'posted':
            self.new(_('Invoice posted: %s', move.name))

    # -------------------------------------------------------------- job entry
    def run(self, job_type, remote_id):
        """Returns (status, record or None, message)."""
        self.notes, self.created, self.warnings, self.last_name = [], 0, 0, ''
        fn = {'contacts': self.partner, 'products': self.product, 'sales': self.sale,
              'deliveries': self.picking, 'invoices': self.invoice,
              'payments': self.payment_with_invoices}[job_type]
        rec = fn(remote_id)
        if job_type == 'contacts':   # files may have been added since the first run
            self.docs('res.partner', remote_id, rec)
        if job_type == 'products':
            self.docs('product.product', remote_id, rec)
            tmpl = self.rc.read_one('product.product', remote_id, ['product_tmpl_id'])['product_tmpl_id']
            self.docs('product.template', rid(tmpl), rec.product_tmpl_id)
        self.last_name = rec.display_name if rec else ''
        status = 'warning' if self.warnings else 'success' if self.created else 'skipped'
        return status, rec, '; '.join(self.notes) or _('Already migrated / nothing to add')

"""Migration engine: moves one Odoo 19 record (and what hangs on it) into Odoo 20.

Everything is idempotent: every created/matched record is stored in
migration.map, so re-running a job never duplicates anything.
"""
import base64
import hashlib
import logging
from dateutil.relativedelta import relativedelta
from odoo import _, fields
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare

from .client import RemoteClient, rid, rids

_logger = logging.getLogger(__name__)

PARTNER_PLAIN = ['name', 'is_company', 'type', 'street', 'street2', 'city', 'zip', 'phone', 'mobile',
                 'email', 'website', 'vat', 'ref', 'function', 'comment', 'active', 'barcode',
                 'company_registry', 'customer_rank', 'supplier_rank']
PARTNER_READ = PARTNER_PLAIN + ['display_name', 'parent_id', 'state_id', 'country_id', 'lang', 'user_id', 'category_id',
                                'property_payment_term_id', 'company_id']
PRODUCT_PLAIN = ['default_code', 'barcode', 'list_price', 'standard_price', 'type', 'is_storable',
                 'sale_ok', 'purchase_ok', 'description_sale', 'weight', 'volume', 'can_be_expensed',
                 'hr_expense_ok', 'expense_policy']
PRODUCT_READ = PRODUCT_PLAIN + ['name', 'display_name', 'active', 'categ_id', 'uom_id', 'uom_po_id', 'taxes_id',
                                'tax_ids', 'supplier_taxes_id', 'company_id']
EMPLOYEE_PLAIN = ['name', 'work_email', 'work_phone', 'mobile_phone', 'barcode', 'job_title', 'active']
EMPLOYEE_READ = EMPLOYEE_PLAIN + ['display_name', 'company_id', 'department_id', 'job_id', 'parent_id',
                                  'user_id', 'category_ids']
EXPENSE_READ = ['name', 'date', 'employee_id', 'product_id', 'quantity', 'unit_amount', 'price_unit',
                'total_amount', 'total_amount_currency', 'amount_total', 'currency_id', 'payment_mode',
                'description', 'reference', 'vendor_id', 'tax_ids', 'company_id', 'state',
                'approval_state', 'approval_date', 'account_id', 'sheet_id']
SO_READ = ['name', 'state', 'date_order', 'validity_date', 'partner_id', 'partner_invoice_id',
           'partner_shipping_id', 'user_id', 'payment_term_id', 'pricelist_id', 'warehouse_id',
           'client_order_ref', 'origin', 'note', 'currency_id', 'order_line', 'invoice_ids',
           'invoice_status', 'locked', 'commitment_date', 'amount_total']
SOL_READ = ['price_subtotal', 'sequence', 'display_type', 'name', 'product_id', 'product_uom_qty', 'price_unit', 'discount',
            'qty_delivered', 'tax_id', 'tax_ids', 'product_uom', 'product_uom_id']
PICK_READ = ['name', 'state', 'partner_id', 'scheduled_date', 'date_done', 'date_deadline', 'origin',
             'picking_type_code', 'move_ids', 'move_ids_without_package']
MOVE_READ = ['name', 'description_picking', 'product_id', 'product_uom_qty', 'quantity', 'product_uom',
             'state', 'sale_line_id', 'date']
INV_READ = ['name', 'move_type', 'state', 'partner_id', 'invoice_date', 'invoice_date_due', 'date', 'ref',
            'payment_reference', 'invoice_origin', 'invoice_payment_term_id', 'journal_id', 'currency_id',
            'invoice_user_id', 'narration', 'invoice_line_ids', 'payment_state', 'amount_total',
            'amount_residual', 'matched_payment_ids', 'x_studio_job_number']
AML_READ = ['sequence', 'display_type', 'name', 'product_id', 'quantity', 'price_unit', 'discount',
            'tax_ids', 'product_uom_id', 'account_id', 'sale_line_ids']
PAY_READ = ['name', 'amount', 'date', 'payment_type', 'partner_type', 'partner_id', 'journal_id',
            'currency_id', 'memo', 'ref', 'state']
# ---- purchase (each list holds the Odoo 19 AND Odoo 20 names; unknown ones are skipped by the client)
PO_READ = ['name', 'state', 'locked', 'priority', 'origin', 'partner_ref', 'date_order', 'date_approve',
           'date_planned', 'partner_id', 'dest_address_id', 'currency_id', 'payment_term_id', 'user_id', 'note',
           'picking_type_id', 'order_line', 'invoice_ids', 'picking_ids', 'invoice_status', 'receipt_status',
           'effective_date', 'acknowledged', 'amount_total', 'x_studio_job_number', 'x_studio_job_code']
POL_READ = ['sequence', 'display_type', 'name', 'product_id', 'product_qty', 'product_uom', 'product_uom_id',
            'uom_id', 'price_unit', 'discount', 'taxes_id', 'tax_ids', 'date_planned', 'qty_received',
            'is_downpayment', 'price_subtotal', 'price_total']
PO_PICK_READ = PICK_READ + ['picking_type_id', 'location_id', 'location_dest_id', 'return_id', 'backorder_id']
PO_MOVE_READ = MOVE_READ + ['uom_id', 'purchase_line_id', 'origin_returned_move_id', 'to_refund']
BILL_READ = INV_READ + ['amount_residual', 'invoice_currency_rate', 'company_currency_id', 'matched_payment_ids',
                        'message_main_attachment_id', 'x_studio_job_code']
BILL_LINE_READ = AML_READ + ['purchase_line_id', 'price_subtotal', 'price_total']
BILL_PAY_READ = PAY_READ + ['move_id', 'payment_reference']


class Migrator:
    _taxes_job = False      # True only while the Taxes job runs

    def __init__(self, env, cfg):
        self.env = env
        self.cfg = cfg
        self.company = cfg.company_id
        self.rcid = cfg.remote_company_id.remote_id
        self.rc = RemoteClient(cfg.url, cfg.database, cfg.sudo().api_key, self.rcid,
                               all_company_ids=[c.remote_id for c in cfg.remote_company_ids])
        self.Map = env['migration.map'].sudo()
        self.reset()

    def reset(self):
        self.cache, self.memo = {}, {}
        self._docs = []
        self.notes, self.created, self.warnings, self.last_name = [], 0, 0, ''
        self._users_to_archive = set()
        self._employees_in_progress = set()

    # ------------------------------------------------------------------ utils
    @staticmethod
    def remote_model(jtype):
        return {
            'chart_of_accounts': 'account.account',
            'journals': 'account.journal',
            'taxes': 'account.tax',
            'contacts': 'res.partner',
            'products': 'product.product',
            'employees': 'hr.employee',
            'expense_categories': 'product.product',
            'expenses': 'hr.expense',
            'sales': 'sale.order',
            'purchase': 'purchase.order',
        }[jtype]

    def remote_domain(self, jtype, date_from, date_to):
        """Returns (model, domain, order, active_test) to list the Odoo 19 ids of a job."""
        co = ['|', ('company_id', '=', False), ('company_id', '=', self.rcid)]
        if jtype == 'chart_of_accounts':
            fields_ = self.rc.fields('account.account')
            # Odoo 17+: company_ids (M2M). Older: company_id.
            if 'company_ids' in fields_:
                dom = ['|', ('company_ids', 'in', [self.rcid]), ('company_ids', '=', False)]
            elif 'company_id' in fields_:
                dom = list(co)
            else:
                dom = []
            return 'account.account', dom, 'code, id', False
        if jtype == 'journals':
            fields_ = self.rc.fields('account.journal')
            if 'company_id' not in fields_:
                raise UserError(_('account.journal has no company_id on Odoo 19; check Accounting is installed.'))
            return 'account.journal', [('company_id', '=', self.rcid)], 'type, code, id', False
        if jtype == 'taxes':
            # 'group' sorts before 'percent': groups first, so their children can be matched through them
            return 'account.tax', [('company_id', '=', self.rcid)], 'amount_type, sequence, id', False
        if jtype == 'contacts':
            dom = list(co)
            if self.cfg.partner_scope == 'customers' and 'customer_rank' in self.rc.fields('res.partner'):
                dom.append(('customer_rank', '>', 0))
            return 'res.partner', dom, 'id', True
        if jtype == 'products':
            return 'product.product', list(co), 'id', True
        if jtype == 'employees':
            fields_ = self.rc.fields('hr.employee')
            dom = list(co) if 'company_id' in fields_ else []
            return 'hr.employee', dom, 'id', False
        if jtype == 'expense_categories':
            fields_ = self.rc.fields('product.product')
            flag = next((f for f in ('can_be_expensed', 'hr_expense_ok') if f in fields_), None)
            if not flag:
                raise UserError(_('Odoo 19 does not expose can_be_expensed / hr_expense_ok on product.product. Check that the Expenses app is installed and the API user can read product fields.'))
            dom = list(co) if 'company_id' in fields_ else []
            dom.append((flag, '=', True))
            return 'product.product', dom, 'id', False
        if jtype == 'expenses':
            fields_ = self.rc.fields('hr.expense')
            if 'date' not in fields_ or 'company_id' not in fields_:
                raise UserError(_('The Odoo 19 hr.expense model is missing date or company_id. Check the Expenses app and API access.'))
            if not date_from or not date_to:
                raise UserError(_('Please set the expense date range.'))
            return 'hr.expense', [
                ('company_id', '=', self.rcid),
                ('date', '>=', str(date_from)),
                ('date', '<=', str(date_to)),
            ], 'date, id', False
        if jtype == 'purchase':
            if not date_from or not date_to:
                raise UserError(_('Please set the purchase order date range.'))
            return 'purchase.order', [
                ('company_id', '=', self.rcid),
                ('date_order', '>=', '%s 00:00:00' % date_from),
                ('date_order', '<=', '%s 23:59:59' % date_to),
            ], 'date_order, id', False
        return 'sale.order', [
            ('company_id', '=', self.rcid),
            ('date_order', '>=', '%s 00:00:00' % date_from),
            ('date_order', '<=', '%s 23:59:59' % date_to),
        ], 'date_order, id', False

    def lf(self, model, *cands):
        fields_ = self.env[model]._fields
        return next((c for c in cands if c in fields_), None)

    def plain(self, model, data, names):
        """Copy scalar values from a remote read to vals, only for fields that exist locally."""
        local = self.env[model]._fields
        vals = {}
        for n in names:
            if n in data and n in local and data[n] is not None and local[n].type not in (
                    'many2one', 'one2many', 'many2many', 'binary', 'html'):
                vals[n] = data[n]
        return vals

    def _note(self, msg):
        self.notes.append(msg)

    def _warn(self, msg):
        self.warnings += 1
        self.notes.append('WARNING: ' + msg)

    def _memo(self, key, fn):
        if key not in self.memo:
            self.memo[key] = fn()
        return self.memo[key]

    def _mapped(self, rmodel, remote_id):
        """Return the Odoo 20 record linked to this Odoo 19 id, if it belongs to the
        current migration company. Map entries for another company are ignored so
        multi-company runs do not hit record rules (e.g. tax of PRIVATE LIMITED
        while migrating PTE. LTD.)."""
        key = (rmodel, remote_id)
        rec = self.cache.get(key)
        if rec is not None:
            try:
                if rec.exists():
                    return rec
            except Exception:  # noqa - multi-company access
                self.cache.pop(key, None)
        m = self.Map.search([('config_id', '=', self.cfg.id), ('remote_model', '=', rmodel),
                             ('remote_id', '=', remote_id)], limit=1)
        if not m:
            return None
        # Browse with sudo so a map pointing at another company's record does not
        # raise "doesn't have 'read' access" under allowed_company_ids.
        rec = self.env[m.local_model].sudo().with_context(active_test=False).browse(m.local_id)
        if not rec.exists():
            m.unlink()
            return None
        if 'company_id' in rec._fields and rec.company_id and rec.company_id != self.company:
            # Stale / cross-company map — do not use it for this company.
            return None
        if 'company_ids' in rec._fields and rec.company_ids and self.company not in rec.company_ids:
            return None
        # Re-browse in the job env so further writes respect company rules.
        rec = self.env[m.local_model].with_context(active_test=False).browse(rec.id)
        self.cache[key] = rec
        return rec

    def _link(self, rmodel, remote_id, rec):
        existing = self.Map.search([
            ('config_id', '=', self.cfg.id),
            ('remote_model', '=', rmodel),
            ('remote_id', '=', remote_id),
        ], limit=1)
        if existing:
            if existing.local_id != rec.id or existing.local_model != rec._name:
                # Remap when the previous target was another company or a deleted row.
                existing.write({'local_model': rec._name, 'local_id': rec.id})
        else:
            self.Map.create({
                'config_id': self.cfg.id,
                'remote_model': rmodel,
                'remote_id': remote_id,
                'local_model': rec._name,
                'local_id': rec.id,
            })
        self.cache[(rmodel, remote_id)] = rec

    def _sql(self, query, params):
        self.env.flush_all()
        self.env.cr.execute(query, params)
        self.env.invalidate_all()

    # ------------------------------------------------------- master data maps
    def country(self, remote_id):
        if not remote_id:
            return self.env['res.country']

        def f():
            code = self.rc.read_one('res.country', remote_id, ['code'])['code']
            return self.env['res.country'].search([('code', '=', code)], limit=1)
        return self._memo(('country', remote_id), f)

    def state(self, remote_id):
        if not remote_id:
            return self.env['res.country.state']

        def f():
            d = self.rc.read_one('res.country.state', remote_id, ['code', 'country_id'])
            country = self.country(rid(d.get('country_id')))
            return self.env['res.country.state'].search(
                [('code', '=', d['code']), ('country_id', '=', country.id)], limit=1)
        return self._memo(('state', remote_id), f)

    def currency(self, remote_id):
        def f():
            name = self.rc.read_one('res.currency', remote_id, ['name'])['name']
            cur = self.env['res.currency'].with_context(active_test=False).search([('name', '=', name)], limit=1)
            if not cur:
                raise UserError(_('Currency %s does not exist in Odoo 20.', name))
            if not cur.active:
                cur.sudo().active = True
                self._note(_('Currency %s activated', name))
            return cur
        return self._memo(('currency', remote_id), f)

    def categ(self, remote_id):
        def f():
            full = self.rc.read_one('product.category', remote_id, ['complete_name'])['complete_name']
            Cat, parent = self.env['product.category'], self.env['product.category']
            for part in [p.strip() for p in full.split(' / ')]:
                cat = Cat.search([('name', '=', part), ('parent_id', '=', parent.id or False)], limit=1)
                if not cat:
                    cat = Cat.create({'name': part, 'parent_id': parent.id or False})
                    self._note(_('Product category created: %s', cat.complete_name))
                parent = cat
            return parent
        return self._memo(('categ', remote_id), f)

    def uom(self, remote_id):
        def f():
            U = self.env['uom.uom'].with_context(active_test=False)
            d = self.rc.read_one('uom.uom', remote_id, ['name', 'factor', 'factor_inv', 'rounding', 'uom_type',
                                                        'category_id', 'relative_factor', 'relative_uom_id'])
            u = U.search([('name', '=', d['name'])], limit=1)
            if u:
                if not u.active:
                    u.sudo().active = True
                return u
            local, vals = U._fields, {'name': d['name']}
            try:
                with self.env.cr.savepoint():
                    for n in ('factor', 'factor_inv', 'rounding', 'uom_type', 'relative_factor'):
                        if n in d and n in local and d[n] is not None:
                            vals[n] = d[n]
                    if d.get('category_id') and 'category_id' in local:
                        cat_model = local['category_id'].comodel_name
                        remote_rel = self.rc.fields('uom.uom')['category_id']['relation']
                        cname = self.rc.read_one(remote_rel, rid(d['category_id']), ['name'])['name']
                        Cat = self.env[cat_model]
                        cat = Cat.search([('name', '=', cname)], limit=1) or Cat.create({'name': cname})
                        vals['category_id'] = cat.id
                    if d.get('relative_uom_id') and 'relative_uom_id' in local and rid(d['relative_uom_id']) != remote_id:
                        vals['relative_uom_id'] = self.uom(rid(d['relative_uom_id'])).id
                    u = U.create(vals)
                self._note(_('Unit of measure created: %s', u.name))
                return u
            except Exception as exc:  # noqa
                self._warn(_('Could not create UoM %(n)s (%(e)s); using Units.', n=d['name'], e=exc))
                return self.env.ref('uom.product_uom_unit')
        return self._memo(('uom', remote_id), f)

    # ------------------------------------------------------------------ taxes
    _TAX_FIELDS = [
        'name', 'type_tax_use', 'amount', 'amount_type', 'price_include', 'price_include_override',
        'include_base_amount', 'description', 'children_tax_ids', 'sequence', 'is_base_affected',
        'tax_group_id', 'country_id', 'active', 'invoice_label',
        'invoice_repartition_line_ids', 'refund_repartition_line_ids']

    def _tax_data(self, remote_id):
        def f():
            available = self.rc.fields('account.tax')
            return self.rc.read_one('account.tax', remote_id, [n for n in self._TAX_FIELDS if n in available])
        return self._memo(('tax_data', remote_id), f)

    def _tax_model(self):
        return self.env['account.tax'].with_company(self.company).with_context(active_test=False)

    def _own_tax(self, remote_id):
        """Mapped tax only if it belongs to the company being migrated."""
        t = self._mapped('account.tax', remote_id)
        if not t:
            return None
        # Defensive: company already checked in _mapped via sudo.
        try:
            return t if t.company_id == self.company else None
        except Exception:  # noqa
            return None

    def _find_tax(self, d):
        """Existing Odoo 20 tax with the same name, type and rate for this company only."""
        domain = [('company_id', '=', self.company.id), ('type_tax_use', '=', d.get('type_tax_use')),
                  ('amount_type', '=', d.get('amount_type')), ('name', '=ilike', self._esc_like(d['name']))]
        if d.get('amount_type') != 'group':
            domain.append(('amount', '=', d.get('amount')))
        found = self._tax_model().search(domain)
        country = self.company.account_fiscal_country_id
        return (found.filtered(lambda t: t.country_id == country) or found)[:1]

    @staticmethod
    def _gst_kind(name):
        return next((k for k in ('CGST', 'SGST', 'UTGST', 'IGST', 'CESS') if k in (name or '').upper()), '')

    def _child_tax(self, remote_id, parent):
        """Child of a group: by name, else the child of the existing group with the same GST type and rate."""
        hit = self._own_tax(remote_id)
        if hit:
            return hit
        d = self._tax_data(remote_id)
        found = self._find_tax(d)
        if not found and parent:
            same = parent.with_context(active_test=False).children_tax_ids.filtered(
                lambda c: c.amount_type == d.get('amount_type') and abs(c.amount - (d.get('amount') or 0)) < 0.0001
                and self._gst_kind(c.name) == self._gst_kind(d['name']))
            if len(same) == 1:
                found = same
                self._note(_('Child tax %(a)s mapped to %(b)s', a=d['name'], b=found.name))
        if found:
            self._link('account.tax', remote_id, found)
            return found
        return self.tax(remote_id)

    def _sync_children(self, tax, children):
        if not children or set(tax.children_tax_ids.ids) == set(children.ids):
            return
        names = lambda recs: ', '.join(recs.mapped('name')) or '-'
        used = self.env['account.move.line'].sudo().search_count(
            ['|', ('tax_ids', 'in', tax.ids), ('group_tax_id', '=', tax.id)], limit=1)
        # an existing, filled group is only changed by the Taxes job, and never once it has entries
        if tax.children_tax_ids and (used or not self._taxes_job):
            self._warn(_('Tax group %(g)s has different children (Odoo 20: %(a)s; from Odoo 19: %(b)s)%(u)s',
                         g=tax.name, a=names(tax.children_tax_ids), b=names(children),
                         u=_(', already used in entries so not changed') if used else _('; review manually')))
            return
        try:
            with self.env.cr.savepoint():
                tax.write({'children_tax_ids': [(6, 0, children.ids)]})
            self.created += 1
            self._note(_('Child taxes set on %(g)s: %(c)s', g=tax.name, c=names(children)))
        except Exception as exc:  # noqa
            self._warn(_('Could not set the child taxes of %(g)s: %(e)s', g=tax.name, e=exc))

    def _repartition_commands(self, d):
        ids = rids(d.get('invoice_repartition_line_ids')) + rids(d.get('refund_repartition_line_ids'))
        if not ids:
            return []
        rows = self.rc.read('account.tax.repartition.line', ids,
                            ['document_type', 'repartition_type', 'factor_percent', 'account_id', 'sequence'])
        commands, missing = [(5, 0, 0)], set()
        for r in rows:
            account = self._po_account(rid(r['account_id'])) if rid(r.get('account_id')) else None
            if rid(r.get('account_id')) and not account:
                missing.add(r['account_id'][1] if isinstance(r['account_id'], list) else str(r['account_id']))
            commands.append((0, 0, {
                'document_type': r['document_type'], 'repartition_type': r['repartition_type'],
                'factor_percent': r.get('factor_percent') or 0.0, 'sequence': r.get('sequence') or 1,
                'account_id': account.id if account else False}))
        if missing:
            self._warn(_('Tax %(t)s: account(s) not found in Odoo 20, left empty: %(a)s',
                         t=d['name'], a=', '.join(sorted(missing))))
        return commands

    def tax(self, remote_id):
        def f():
            d = self._tax_data(remote_id)
            T = self._tax_model()
            group = d.get('amount_type') == 'group'
            t = self._own_tax(remote_id) or self._find_tax(d)

            children = T.browse()
            if group:
                for child_id in rids(d.get('children_tax_ids')):
                    children |= self._child_tax(child_id, t)
                if not children:
                    self._warn(_('Source group tax %s has no child taxes.', d['name']))
                if not t and children:      # renamed group: the one with exactly these children
                    same = T.search([('company_id', '=', self.company.id), ('amount_type', '=', 'group'),
                                     ('type_tax_use', '=', d.get('type_tax_use'))]).filtered(
                        lambda g: set(g.children_tax_ids.ids) == set(children.ids))
                    if len(same) == 1:
                        t = same
                        self._note(_('Tax group %(a)s mapped to %(b)s', a=d['name'], b=t.name))

            if t:
                if group:
                    self._sync_children(t, children)
                self._link('account.tax', remote_id, t)
                return t

            # --- Create new tax only if nothing matches ---
            names = [n for n in self._TAX_FIELDS if n not in (
                'children_tax_ids', 'tax_group_id', 'invoice_repartition_line_ids', 'refund_repartition_line_ids')]
            vals = self.plain('account.tax', d, names)
            vals['company_id'] = self.company.id
            vals['country_id'] = self.company.account_fiscal_country_id.id
            vals['active'] = True
            if children:
                vals['children_tax_ids'] = [(6, 0, children.ids)]
            if not group:
                commands = self._repartition_commands(d)
                if commands:
                    vals['repartition_line_ids'] = commands

            # tax_group_id is NOT NULL on account.tax in Odoo 20.
            # Prefer the source tax group when it can be mapped; otherwise
            # reuse any existing group, or create a company default.
            if 'tax_group_id' in T._fields:
                TaxGroup = self.env['account.tax.group'].with_context(active_test=False)
                tg = False
                own = [('company_id', 'in', [False, self.company.id]),
                       ('country_id', 'in', [False, self.company.account_fiscal_country_id.id])]
                src_tg_id = rid(d.get('tax_group_id'))
                if src_tg_id:
                    try:
                        src_tg = self.rc.read_one('account.tax.group', src_tg_id, ['name', 'country_id'])
                        tg = TaxGroup.search(own + [('name', '=', src_tg.get('name'))], limit=1)
                        if not tg and src_tg.get('name'):
                            tg_vals = {'name': src_tg['name']}
                            if 'company_id' in TaxGroup._fields:
                                tg_vals['company_id'] = self.company.id
                            tg_vals['country_id'] = self.company.account_fiscal_country_id.id
                            tg = TaxGroup.create(tg_vals)
                            self._note(_('Tax group created: %s', tg.name))
                    except Exception as exc:  # noqa
                        self._warn(_('Could not map source tax group: %s', exc))
                if not tg:
                    tg = (
                        TaxGroup.search(own + [('name', 'ilike', 'GST')], limit=1)
                        or TaxGroup.search(own + [('name', 'ilike', 'VAT')], limit=1)
                        or TaxGroup.search(own + [('name', 'ilike', 'Tax')], limit=1)
                        or TaxGroup.search(own, limit=1)
                    )
                if not tg:
                    tg_vals = {'name': 'Taxes'}
                    if 'company_id' in TaxGroup._fields:
                        tg_vals['company_id'] = self.company.id
                    country = self.company.country_id
                    if country and 'country_id' in TaxGroup._fields:
                        tg_vals['country_id'] = country.id
                    tg = TaxGroup.create(tg_vals)
                    self._note(_('Default tax group created: %s', tg.name))
                vals['tax_group_id'] = tg.id

            t = T.create(vals)
            if self._taxes_job and d.get('active') is False:
                t.active = False
            self.created += 1
            self._note(_('Tax created: %s (please check accounts and tax grids)', t.name))
            self._link('account.tax', remote_id, t)
            return t

        return self._memo(('tax', remote_id), f)

    def _one_tax(self, remote_id):
        self._taxes_job = True
        try:
            rec = self.tax(remote_id)
        finally:
            self._taxes_job = False
        self.last_name = rec.display_name
        if rec.amount_type == 'group':
            self._note(_('Child taxes: %s', ', '.join(
                rec.with_context(active_test=False).children_tax_ids.mapped('name')) or '-'))
        status = 'warning' if self.warnings else 'success' if self.created else 'skipped'
        return status, rec, '; '.join(self.notes) or _('Matched an existing tax: %s', rec.name)

    def job_number(self, value):
        """Resolve the source job number to a company analytic account."""
        if isinstance(value, (list, tuple)):    # many2one in Odoo 19
            value = value[1]
        if not value or not str(value).strip():
            return False
        value = str(value).strip()

        def f():
            A = self.env['account.analytic.account'].with_context(active_test=False)
            accounts = A.search([
                ('name', '=', value),
                ('company_id', 'in', [False, self.company.id])
            ])
            if accounts:
                own = accounts.filtered(lambda a: a.company_id == self.company) or accounts
                if len(own) > 1:
                    self._note(_('%(n)s analytic accounts are named %(v)s: the oldest one is used', n=len(own), v=value))
                return own.sorted('id')[:1]

            vals = {
                'name': value,
                'company_id': self.company.id,
            }

            # Odoo 20 requires plan_id
            if 'plan_id' in A._fields:
                Plan = self.env['account.analytic.plan']
                plan = Plan.search([], limit=1)     # plans have no company in Odoo 20
                if not plan:
                    plan = Plan.create({'name': 'Default'})
                    self._note(_('Analytic plan created: Default'))
                vals['plan_id'] = plan.id

            account = A.create(vals)
            self._note(_('Job Number created: %s', value))
            return account

        return self._memo(('job_number', value), f)

    def taxes(self, remote_ids):
        return [self.tax(i).id for i in rids(remote_ids)]

    def payment_term(self, remote_id):
        def f():
            d = self.rc.read_one('account.payment.term', remote_id, ['name', 'line_ids'])
            T = self.env['account.payment.term'].with_context(active_test=False)
            t = T.search([('name', '=', d['name']), ('company_id', 'in', [False, self.company.id])], limit=1)
            if t:
                return t
            t = T.create({'name': d['name'], 'company_id': self.company.id})
            try:
                with self.env.cr.savepoint():
                    lines = self.rc.read('account.payment.term.line', rids(d.get('line_ids')), ['nb_days'])
                    if len(lines) == 1 and t.line_ids and 'nb_days' in t.line_ids[0]._fields:
                        t.line_ids[0].write({'nb_days': lines[0].get('nb_days') or 0})
            except Exception:  # noqa
                pass
            self._note(_('Payment term created: %s (verify its lines)', t.name))
            return t
        return self._memo(('term', remote_id), f)

    def user(self, remote_id):
        def f():
            d = self.rc.read_one('res.users', remote_id, ['login', 'name', 'email'])
            U = self.env['res.users'].sudo().with_context(active_test=False)
            u = U.search([('login', '=', d['login'])], limit=1)
            if u:
                if not u.active:
                    u.write({'active': True})
                    self._users_to_archive.add(u.id)
                    self._note(
                        _('Archived salesperson temporarily activated: %s', u.name)
                    )
                return u

            u = U.create({
                'name': d['name'],
                'login': d['login'],
                'email': d.get('email') or d['login'],
                'active': True,
                'company_id': self.company.id,
                'company_ids': [(6, 0, [self.company.id])]
            })

            self._users_to_archive.add(u.id)

            self._note(
                _('Salesperson created temporarily active: %s', u.name)
            )
            return u

        return self._memo(('user', remote_id), f)

    # def user(self, remote_id):
    #     def f():
    #         d = self.rc.read_one('res.users', remote_id, ['login', 'name', 'email'])
    #         U = self.env['res.users'].sudo().with_context(active_test=False)
    #         u = U.search([('login', '=', d['login'])], limit=1)
    #         if u:
    #             return u
    #         u = U.create({'name': d['name'], 'login': d['login'], 'email': d.get('email') or d['login'],
    #                       'active': False, 'company_id': self.company.id,
    #                       'company_ids': [(6, 0, [self.company.id])]})
    #         self._note(_('Salesperson created (archived, no login): %s', u.name))
    #         return u
    #     return self._memo(('user', remote_id), f)

    def pricelist(self, remote_id):
        """Map pricelist by name + currency for this company. Name-only match can pick an
        INR list while the Odoo 19 order is SGD (multi-company shared names)."""
        def f():
            d = self.rc.read_one('product.pricelist', remote_id, ['name', 'currency_id'])
            P = self.env['product.pricelist'].with_context(active_test=False)
            currency = self.currency(rid(d['currency_id'])) if rid(d.get('currency_id')) else False
            domain = [('name', '=', d['name']), ('company_id', 'in', [False, self.company.id])]
            candidates = P.search(domain)
            # Prefer same currency
            if currency:
                same_cur = candidates.filtered(lambda p: p.currency_id == currency)
                if same_cur:
                    return same_cur[0]
            elif candidates:
                return candidates[0]
            # Create company-specific list with the source currency
            vals = {'name': d['name'], 'company_id': self.company.id}
            if currency:
                vals['currency_id'] = currency.id
            p = P.create(vals)
            self._note(_('Pricelist created: %s (%s)', p.name, currency.name if currency else 'default'))
            return p
        return self._memo(('pricelist', remote_id), f)

    def warehouse(self, remote_id):
        def f():
            W = self.env['stock.warehouse']
            if remote_id:
                d = self.rc.read_one('stock.warehouse', remote_id, ['name', 'code'])
                w = W.search([('company_id', '=', self.company.id), '|', ('name', '=', d['name']),
                              ('code', '=', d['code'])], limit=1)
                if w:
                    return w
            return W.search([('company_id', '=', self.company.id)], limit=1)
        return self._memo(('wh', remote_id), f)

    def journal(self, remote_id):
        """Map or create a journal. Prefer exact code, then name, then type fallback."""
        if not remote_id:
            return self.env['account.journal']

        def f():
            hit = self._mapped('account.journal', remote_id)
            if hit:
                return hit
            status, rec, _msg = self._one_journal(remote_id)
            if not rec:
                d = self.rc.read_one('account.journal', remote_id, ['name', 'code', 'type'])
                raise UserError(_('No %(t)s journal found in Odoo 20 for company %(c)s (source: %(n)s / %(cde)s).',
                                  t=d.get('type'), c=self.company.name,
                                  n=d.get('name'), cde=d.get('code')))
            return rec
        return self._memo(('journal', remote_id), f)

    def account(self, remote_id):
        """Map or create a GL account by code (and name/type fallback)."""
        if not remote_id:
            return self.env['account.account']

        def f():
            hit = self._mapped('account.account', remote_id)
            if hit:
                return hit
            status, rec, _msg = self._one_account(remote_id)
            return rec or self.env['account.account']
        return self._memo(('account', remote_id), f)

    def partner_tags(self, remote_ids):
        ids = []
        Tag = self.env['res.partner.category']
        for d in self.rc.read('res.partner.category', rids(remote_ids), ['name']):
            tag = Tag.search([('name', '=', d['name'])], limit=1) or Tag.create({'name': d['name']})
            ids.append(tag.id)
        return ids

    # ------------------------------------------------------------- partners
    @staticmethod
    def _norm(text):
        return ' '.join((text or '').split()).casefold()

    @staticmethod
    def _esc_like(text):
        return (text or '').replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')

    def _match_partner(self, P, cdom, d, parent):
        """Match an Odoo 19 contact to Odoo 20 by DISPLAY NAME (no email/VAT guessing)."""
        remote_disp = self._norm(d.get('display_name') or d['name'])
        cands = P.search(cdom + [('name', '=ilike', self._esc_like(d['name']))])
        cands = cands.filtered(lambda r: self._norm(r.display_name) == remote_disp)
        if not cands:
            return P.browse()
        if parent:
            same_parent = cands.filtered(lambda r: r.parent_id == parent)
            if same_parent:
                cands = same_parent
        same_type = cands.filtered(lambda r: r.is_company == bool(d.get('is_company')))
        return (same_type or cands)[:1]

    def partner(self, remote_id, create=True, _depth=0):
        P = self.env['res.partner']
        if not remote_id:
            return P
        hit = self._mapped('res.partner', remote_id)
        if hit:
            return hit
        d = self.rc.read_one('res.partner', remote_id, PARTNER_READ)
        self.last_name = self.last_name or d.get('name')
        P = P.with_context(active_test=False)
        cdom = ['|', ('company_id', '=', False), ('company_id', '=', self.company.id)]
        parent = P.browse()
        if rid(d.get('parent_id')) and _depth < 5:
            parent = self.partner(rid(d['parent_id']), create=True, _depth=_depth + 1)
        match = self._match_partner(P, cdom, d, parent)
        if match:
            self._link('res.partner', remote_id, match)
            self._note(_('Contact matched: %s', match.display_name))
            return match
        if not create:
            raise UserError(_("Customer '%s' does not exist in Odoo 20 (auto-create is off).", d['name']))
        vals = self.plain('res.partner', d, PARTNER_PLAIN)
        vals['company_id'] = self.company.id if rid(d.get('company_id')) else False
        if parent:
            vals['parent_id'] = parent.id
        country = self.country(rid(d.get('country_id')))
        if country:
            vals['country_id'] = country.id
        st = self.state(rid(d.get('state_id')))
        if st:
            vals['state_id'] = st.id
        if rid(d.get('user_id')):
            vals['user_id'] = self.user(rid(d['user_id'])).id
        if d.get('lang') and self.env['res.lang'].search_count([('code', '=', d['lang'])]):
            vals['lang'] = d['lang']
        if d.get('category_id'):
            vals['category_id'] = [(6, 0, self.partner_tags(d['category_id']))]
        if rid(d.get('property_payment_term_id')) and 'property_payment_term_id' in P._fields:
            vals['property_payment_term_id'] = self.payment_term(rid(d['property_payment_term_id'])).id
        rec = P.create(vals)
        self._link('res.partner', remote_id, rec)
        self.created += 1
        self._note(_('Contact created: %s', rec.display_name))
        return rec

    # -------------------------------------------------------- HR master data
    def department(self, remote_id, _depth=0):
        Department = self.env['hr.department'].with_context(active_test=False)
        if not remote_id:
            return Department
        hit = self._mapped('hr.department', remote_id)
        if hit:
            return hit
        d = self.rc.read_one('hr.department', remote_id, ['name', 'parent_id', 'company_id'])
        parent = Department.browse()
        if rid(d.get('parent_id')) and _depth < 5:
            parent = self.department(rid(d['parent_id']), _depth + 1)
        domain = [('name', '=', d.get('name') or '')]
        if 'company_id' in Department._fields:
            domain.append(('company_id', 'in', [False, self.company.id]))
        if 'parent_id' in Department._fields:
            domain.append(('parent_id', '=', parent.id or False))
        rec = Department.search(domain, limit=1)
        if not rec:
            vals = {'name': d.get('name') or _('Imported Department')}
            if 'company_id' in Department._fields:
                vals['company_id'] = self.company.id if rid(d.get('company_id')) else False
            if parent and 'parent_id' in Department._fields:
                vals['parent_id'] = parent.id
            rec = Department.create(vals)
            self._note(_('Department created: %s', rec.display_name))
        self._link('hr.department', remote_id, rec)
        return rec

    def job_position(self, remote_id):
        Job = self.env['hr.job'].with_context(active_test=False)
        if not remote_id:
            return Job
        hit = self._mapped('hr.job', remote_id)
        if hit:
            return hit
        d = self.rc.read_one('hr.job', remote_id, ['name', 'department_id', 'company_id'])
        name = d.get('name') or _('Imported Job Position')
        domain = [('name', '=', name)]
        if 'company_id' in Job._fields:
            domain.append(('company_id', 'in', [False, self.company.id]))
        department = self.department(rid(d.get('department_id'))) if rid(d.get('department_id')) else Job.browse()
        if department and 'department_id' in Job._fields:
            domain.append(('department_id', '=', department.id))
        rec = Job.search(domain, limit=1)
        if not rec:
            vals = {'name': name}
            if 'company_id' in Job._fields:
                vals['company_id'] = self.company.id if rid(d.get('company_id')) else False
            if department and 'department_id' in Job._fields:
                vals['department_id'] = department.id
            rec = Job.create(vals)
            self._note(_('Job position created: %s', rec.name))
        self._link('hr.job', remote_id, rec)
        return rec

    def _existing_employee_user(self, remote_user_id):
        if not remote_user_id:
            return self.env['res.users']
        d = self.rc.read_one('res.users', remote_user_id, ['login'])
        if not d.get('login'):
            return self.env['res.users']
        return self.env['res.users'].sudo().with_context(active_test=False).search(
            [('login', '=', d['login'])], limit=1)

    def employee(self, remote_id, _depth=0):
        Employee = self.env['hr.employee'].with_context(active_test=False)
        if not remote_id:
            return Employee
        hit = self._mapped('hr.employee', remote_id)
        if hit:
            return hit
        if remote_id in self._employees_in_progress:
            self._warn(_('Circular employee manager reference at source employee #%s; manager link skipped.', remote_id))
            return Employee

        self._employees_in_progress.add(remote_id)
        try:
            d = self.rc.read_one('hr.employee', remote_id, EMPLOYEE_READ)
            name = d.get('name') or d.get('display_name') or _('Imported Employee')
            self.last_name = self.last_name or name

            # Match by work email first. Fall back to name only when it is unique.
            company_domain = [('company_id', 'in', [False, self.company.id])] if 'company_id' in Employee._fields else []
            match = Employee.browse()
            work_email = (d.get('work_email') or '').strip()
            if work_email and 'work_email' in Employee._fields:
                candidates = Employee.search(company_domain + [('work_email', '=ilike', work_email)])
                if len(candidates) == 1:
                    match = candidates
            if not match:
                candidates = Employee.search(company_domain + [('name', '=ilike', name)])
                if len(candidates) == 1:
                    match = candidates
                elif len(candidates) > 1:
                    self._warn(_('Multiple Odoo 20 employees named %s; created a separate mapped employee instead of guessing.', name))

            if match:
                self._link('hr.employee', remote_id, match)
                self._note(_('Employee matched: %s', match.display_name))
                return match

            vals = self.plain('hr.employee', d, EMPLOYEE_PLAIN)
            vals['name'] = name
            if 'company_id' in Employee._fields:
                vals['company_id'] = self.company.id
            if rid(d.get('department_id')) and 'department_id' in Employee._fields:
                try:
                    vals['department_id'] = self.department(rid(d['department_id'])).id
                except Exception as exc:  # noqa
                    self._warn(_('Department could not be mapped for %(e)s: %(x)s', e=name, x=exc))
            if rid(d.get('job_id')) and 'job_id' in Employee._fields:
                try:
                    vals['job_id'] = self.job_position(rid(d['job_id'])).id
                except Exception as exc:  # noqa
                    self._warn(_('Job position could not be mapped for %(e)s: %(x)s', e=name, x=exc))
            if rid(d.get('parent_id')) and 'parent_id' in Employee._fields and _depth < 5:
                try:
                    manager = self.employee(rid(d['parent_id']), _depth + 1)
                    if manager:
                        vals['parent_id'] = manager.id
                except Exception as exc:  # noqa
                    self._warn(_('Manager could not be mapped for %(e)s: %(x)s', e=name, x=exc))
            if rid(d.get('user_id')) and 'user_id' in Employee._fields:
                try:
                    user = self._existing_employee_user(rid(d['user_id']))
                    if user:
                        vals['user_id'] = user.id
                except Exception as exc:  # noqa
                    self._warn(_('Related user could not be mapped for %(e)s: %(x)s', e=name, x=exc))
            if d.get('category_ids') and 'category_ids' in Employee._fields:
                try:
                    Category = self.env['hr.employee.category'].with_context(active_test=False)
                    tag_ids = []
                    for tag_data in self.rc.read('hr.employee.category', rids(d.get('category_ids')), ['name']):
                        tag = Category.search([('name', '=', tag_data['name'])], limit=1)
                        if not tag:
                            tag = Category.create({'name': tag_data['name']})
                        tag_ids.append(tag.id)
                    if tag_ids:
                        vals['category_ids'] = [(6, 0, tag_ids)]
                except Exception as exc:  # noqa
                    self._warn(_('Employee tags could not be mapped for %(e)s: %(x)s', e=name, x=exc))

            rec = Employee.create(vals)
            self._link('hr.employee', remote_id, rec)
            self.created += 1
            self._note(_('Employee created: %s', rec.display_name))
            return rec
        finally:
            self._employees_in_progress.discard(remote_id)

    # ------------------------------------------------------------- products
    def product(self, remote_id, create=True):
        Prod = self.env['product.product']
        if not remote_id:
            return Prod
        hit = self._mapped('product.product', remote_id)
        d = self.rc.read_one('product.product', remote_id, PRODUCT_READ)
        self.last_name = self.last_name or d.get('name')
        if hit:
            expense_flag = d.get('can_be_expensed')
            if expense_flag is None:
                expense_flag = d.get('hr_expense_ok')
            template = hit.product_tmpl_id
            target_flag = next((f for f in ('can_be_expensed', 'hr_expense_ok') if f in template._fields), None)
            if expense_flag and target_flag and not template[target_flag]:
                template.write({target_flag: True})
                self._note(_('Existing product enabled as an expense category: %s', hit.display_name))
            return hit
        Prod = Prod.with_context(active_test=False)
        cdom = ['|', ('company_id', '=', False), ('company_id', '=', self.company.id)]
        match = Prod.browse()
        remote_disp = self._norm(d.get('display_name') or d['name'])
        cands = Prod.search(cdom + [('name', '=ilike', self._esc_like(d['name']))])
        cands = cands.filtered(lambda r: self._norm(r.display_name) == remote_disp)
        if cands:
            price = d.get('list_price') or 0.0
            match = cands.filtered(lambda r: float_compare(r.list_price, price, precision_digits=2) == 0)[:1]
            if not match:
                self._note(_('Same product name exists but with a different price (Odoo 20: %(a)s, Odoo 19: %(b)s); '
                             'a new product is created.', a=cands[0].list_price, b=price))
        if match:
            expense_flag = d.get('can_be_expensed')
            if expense_flag is None:
                expense_flag = d.get('hr_expense_ok')
            tmpl = match.product_tmpl_id
            target_flag = next((f for f in ('can_be_expensed', 'hr_expense_ok') if f in tmpl._fields), None)
            if expense_flag and target_flag and not tmpl[target_flag]:
                tmpl.write({target_flag: True})
                self._note(_('Existing product enabled as an expense category: %s', match.display_name))
            self._link('product.product', remote_id, match)
            self._note(_('Product matched: %s', match.display_name))
            return match
        if not create:
            raise UserError(_("Product '%s' does not exist in Odoo 20 (auto-create is off).", d['name']))
        T = self.env['product.template']
        vals = self.plain('product.template', d, PRODUCT_PLAIN)
        vals['name'] = d['name']
        vals['company_id'] = self.company.id if rid(d.get('company_id')) else False
        expense_flag = d.get('can_be_expensed')
        if expense_flag is None:
            expense_flag = d.get('hr_expense_ok')
        target_flag = next((f for f in ('can_be_expensed', 'hr_expense_ok') if f in T._fields), None)
        if expense_flag is not None and target_flag:
            vals[target_flag] = bool(expense_flag)
        if rid(d.get('categ_id')):
            vals['categ_id'] = self.categ(rid(d['categ_id'])).id
        if rid(d.get('uom_id')):
            vals['uom_id'] = self.uom(rid(d['uom_id'])).id
        if rid(d.get('uom_po_id')) and 'uom_po_id' in T._fields:
            vals['uom_po_id'] = self.uom(rid(d['uom_po_id'])).id
        sale_tax = d.get('taxes_id') or d.get('tax_ids')
        tax_field = self.lf('product.template', 'taxes_id', 'tax_ids')
        if sale_tax and tax_field:
            vals[tax_field] = [(6, 0, self.taxes(sale_tax))]
        if d.get('supplier_taxes_id') and 'supplier_taxes_id' in T._fields:
            vals['supplier_taxes_id'] = [(6, 0, self.taxes(d['supplier_taxes_id']))]
        if vals.get('barcode') and Prod.search_count([('barcode', '=', vals['barcode'])]):
            self._note(_('Barcode %s already used by another product, not copied', vals.pop('barcode')))
        tmpl = T.create(vals)
        rec = tmpl.product_variant_id
        self._link('product.product', remote_id, rec)
        self.created += 1
        self._note(_('Product created: %s', rec.display_name))
        return rec

    # ------------------------------------------------ chart of accounts / journals
    ACCOUNT_READ = [
        'name', 'code', 'account_type', 'reconcile', 'deprecated', 'currency_id',
        'company_id', 'company_ids', 'tag_ids', 'non_trade', 'note',
    ]
    JOURNAL_READ = [
        'name', 'code', 'type', 'currency_id', 'company_id', 'default_account_id',
        'suspense_account_id', 'profit_account_id', 'loss_account_id',
        'payment_debit_account_id', 'payment_credit_account_id',
        'inbound_payment_method_line_ids', 'outbound_payment_method_line_ids',
        'bank_account_id', 'active',
    ]

    def _one_account(self, remote_id):
        """Create or match one GL account from Odoo 19 into the target company."""
        hit = self._mapped('account.account', remote_id)
        if hit:
            self.last_name = hit.display_name
            # Ensure this company can use the account (multi-company M2M).
            if 'company_ids' in hit._fields and self.company not in hit.company_ids:
                hit.write({'company_ids': [(4, self.company.id)]})
                return 'success', hit, _('Existing account linked to company: %s', hit.display_name)
            return 'skipped', hit, _('Already migrated')

        available = self.rc.fields('account.account')
        fields = [f for f in self.ACCOUNT_READ if f in available]
        d = self.rc.read_one('account.account', remote_id, fields)
        self.last_name = '%s %s' % (d.get('code') or '', d.get('name') or '#%s' % remote_id)

        Account = self.env['account.account'].with_company(self.company).with_context(active_test=False)
        # Prefer company-scoped search; fall back to code only.
        dom_company = []
        if 'company_ids' in Account._fields:
            dom_company = [('company_ids', 'parent_of', self.company.id)]
        elif 'company_id' in Account._fields:
            dom_company = ['|', ('company_id', '=', False), ('company_id', '=', self.company.id)]

        acc = Account.browse()
        if d.get('code'):
            acc = Account.search(dom_company + [('code', '=', d['code'])], limit=1)
            if not acc:
                acc = Account.search([('code', '=', d['code'])], limit=1)
        if not acc and d.get('name') and d.get('account_type'):
            same = Account.search(
                dom_company + [
                    ('name', '=ilike', self._esc_like(d['name'])),
                    ('account_type', '=', d['account_type']),
                ], limit=2)
            if len(same) == 1:
                acc = same

        if acc:
            self._link('account.account', remote_id, acc)
            if 'company_ids' in acc._fields and self.company not in acc.company_ids:
                acc.write({'company_ids': [(4, self.company.id)]})
            self._note(_('Account matched: %s', acc.display_name))
            return 'success', acc, _('Matched existing account')

        # --- create ---
        vals = self.plain('account.account', d, [
            'code', 'name', 'account_type', 'reconcile', 'deprecated', 'non_trade', 'note',
        ])
        if not vals.get('name'):
            raise UserError(_('Account %s has no name on Odoo 19.', remote_id))
        if not vals.get('account_type'):
            # Safe default when source has no type (very old data)
            vals['account_type'] = 'expense'
            self._warn(_('Account %s had no account_type; defaulted to expense. Please review.', self.last_name))

        if 'company_ids' in Account._fields:
            vals['company_ids'] = [(6, 0, [self.company.id])]
        elif 'company_id' in Account._fields:
            vals['company_id'] = self.company.id

        if rid(d.get('currency_id')) and 'currency_id' in Account._fields:
            vals['currency_id'] = self.currency(rid(d['currency_id'])).id

        # Skip name/code uniqueness clashes by slightly adjusting code if needed.
        if vals.get('code') and Account.search_count([('code', '=', vals['code'])]):
            base = vals['code']
            vals['code'] = '%s-%s' % (base, self.company.id)
            self._warn(_('Account code %s already used; created as %s.', base, vals['code']))

        try:
            with self.env.cr.savepoint():
                acc = Account.create(vals)
        except Exception as exc:  # noqa
            raise UserError(_('Could not create account %s: %s', self.last_name, exc))

        self._link('account.account', remote_id, acc)
        self.created += 1
        self._note(_('Account created: %s', acc.display_name))
        return 'success', acc, _('Account created')

    def _one_journal(self, remote_id):
        """Create or match one journal from Odoo 19 into the target company."""
        hit = self._mapped('account.journal', remote_id)
        if hit:
            self.last_name = hit.display_name
            return 'skipped', hit, _('Already migrated')

        available = self.rc.fields('account.journal')
        fields = [f for f in self.JOURNAL_READ if f in available]
        d = self.rc.read_one('account.journal', remote_id, fields)
        self.last_name = '%s (%s)' % (d.get('name') or '#%s' % remote_id, d.get('code') or '')

        Journal = self.env['account.journal'].with_company(self.company).with_context(active_test=False)
        dom = [('company_id', '=', self.company.id)]
        j = Journal.browse()
        if d.get('code'):
            j = Journal.search(dom + [('code', '=', d['code'])], limit=1)
        if not j and d.get('name'):
            j = Journal.search(dom + [('name', '=', d['name'])], limit=1)
        # Do NOT fall back to type-only match here: that would link Sales to the wrong
        # journal when several sale journals exist. Type fallback is only for invoice
        # mapping when the specific journal is missing after migration.

        if j:
            self._link('account.journal', remote_id, j)
            self._note(_('Journal matched: %s', j.display_name))
            return 'success', j, _('Matched existing journal')

        jtype = d.get('type') or 'general'
        allowed_types = {v for v, _l in Journal._fields['type'].selection} if 'type' in Journal._fields else set()
        if allowed_types and jtype not in allowed_types:
            self._warn(_('Journal type %s not valid on Odoo 20; using general.', jtype))
            jtype = 'general' if 'general' in allowed_types else next(iter(allowed_types), 'general')

        vals = {
            'name': d.get('name') or d.get('code') or 'Journal %s' % remote_id,
            'code': d.get('code') or ('J%d' % remote_id)[:5],
            'type': jtype,
            'company_id': self.company.id,
        }
        if 'active' in Journal._fields and d.get('active') is not None:
            vals['active'] = bool(d.get('active'))

        # Unique code per company
        if Journal.search_count(dom + [('code', '=', vals['code'])]):
            base = vals['code']
            vals['code'] = ('%s%s' % (base[:3], self.company.id))[:5]
            self._warn(_('Journal code %s already used; created as %s.', base, vals['code']))

        if rid(d.get('currency_id')) and 'currency_id' in Journal._fields:
            vals['currency_id'] = self.currency(rid(d['currency_id'])).id

        # Link default / suspense / profit / loss accounts when present.
        for src_field, dst_field in (
            ('default_account_id', 'default_account_id'),
            ('suspense_account_id', 'suspense_account_id'),
            ('profit_account_id', 'profit_account_id'),
            ('loss_account_id', 'loss_account_id'),
        ):
            if dst_field not in Journal._fields:
                continue
            if rid(d.get(src_field)):
                acc = self.account(rid(d[src_field]))
                if acc:
                    vals[dst_field] = acc.id

        try:
            with self.env.cr.savepoint():
                j = Journal.create(vals)
        except Exception as exc:  # noqa
            raise UserError(_('Could not create journal %s: %s', self.last_name, exc))

        self._link('account.journal', remote_id, j)
        self.created += 1
        self._note(_('Journal created: %s [%s]', j.name, j.type))
        return 'success', j, _('Journal created')

    # ------------------------------------------------------------ dispatcher
    def migrate_one(self, jtype, remote_id):
        """Returns (status, local record or None, message)."""
        self.notes, self.created, self.warnings, self.last_name = [], 0, 0, ''
        self._users_to_archive = set()
        self._employees_in_progress = set()

        try:
            if jtype == 'chart_of_accounts':
                return self._one_account(remote_id)

            if jtype == 'journals':
                return self._one_journal(remote_id)

            if jtype == 'taxes':
                return self._one_tax(remote_id)

            if jtype == 'contacts':
                return self._one_simple(
                    'res.partner', remote_id, self.partner,
                    _('Matched an existing contact')
                )

            if jtype == 'products':
                return self._one_simple(
                    'product.product', remote_id, self.product,
                    _('Matched an existing product')
                )

            if jtype == 'employees':
                return self._one_simple(
                    'hr.employee', remote_id, self.employee,
                    _('Matched an existing employee')
                )

            if jtype == 'expense_categories':
                return self._one_expense_category(remote_id)

            if jtype == 'expenses':
                return self._one_expense(remote_id)

            if jtype == 'purchase':
                return self._one_purchase(remote_id)

            return self._one_sale(remote_id)

        finally:
            if self._users_to_archive:
                users = self.env['res.users'].sudo().browse(
                    list(self._users_to_archive)
                ).exists()

                users.write({'active': False})

    def _one_simple(self, rmodel, remote_id, fn, matched_msg):
        hit = self._mapped(rmodel, remote_id)
        if hit:
            self.last_name = hit.display_name
            return 'skipped', hit, _('Already migrated')
        rec = fn(remote_id)
        self.last_name = rec.display_name
        status = 'success' if self.created else 'skipped'
        return status, rec, '; '.join(self.notes) or matched_msg

    def _one_expense_category(self, remote_id):
        hit = self._mapped('product.product', remote_id)
        if hit:
            # Products may have been migrated earlier, before the expense category
            # job was run. Ensure the existing product is flagged for Expenses.
            d = self.rc.read_one('product.product', remote_id, PRODUCT_READ)
            flag = d.get('can_be_expensed')
            if flag is None:
                flag = d.get('hr_expense_ok')
            template = hit.product_tmpl_id
            target_flag = next((f for f in ('can_be_expensed', 'hr_expense_ok') if f in template._fields), None)
            if flag and target_flag and not template[target_flag]:
                template.write({target_flag: True})
                self.last_name = hit.display_name
                return 'success', hit, _('Existing product enabled as an expense category')
            self.last_name = hit.display_name
            return 'skipped', hit, _('Expense category already mapped')
        return self._one_simple(
            'product.product', remote_id, self.product,
            _('Matched an existing expense category')
        )

    # --------------------------------------------------------------- expenses
    def _one_expense(self, remote_id):
        hit = self._mapped('hr.expense', remote_id)
        if hit:
            self.last_name = hit.display_name
            self._repair_expense_amount(remote_id, hit)
            self._apply_expense_taxes(self.rc.read_one('hr.expense', remote_id, EXPENSE_READ), hit)
            self._expense_attachments(remote_id, hit)
            status = 'warning' if self.warnings else 'success' if self.created else 'skipped'
            return status, hit, '; '.join(self.notes) or _('Already migrated')

        d = self.rc.read_one('hr.expense', remote_id, EXPENSE_READ)
        self.last_name = d.get('name') or d.get('description') or '#%s' % remote_id
        Expense = self.env['hr.expense'].with_context(active_test=False)

        employee_id = rid(d.get('employee_id'))
        if not employee_id:
            raise UserError(_('Expense %s has no employee on Odoo 19.', self.last_name))
        employee = self.employee(employee_id)
        if not employee:
            raise UserError(_('Could not map the employee for expense %s.', self.last_name))

        product = self.product(rid(d.get('product_id')), create=True) if rid(d.get('product_id')) else self.env['product.product']
        quantity = d.get('quantity') or 1.0
        vals = {
            'company_id': self.company.id,
            'employee_id': employee.id,
            'date': d.get('date') or False,
            'quantity': quantity,
        }
        if product:
            vals['product_id'] = product.id
        if 'name' in Expense._fields and d.get('name'):
            vals['name'] = d['name']
        if 'description' in Expense._fields and d.get('description'):
            vals['description'] = d['description']
        if 'payment_mode' in Expense._fields and d.get('payment_mode') in ('own_account', 'company_account'):
            vals['payment_mode'] = d['payment_mode']
        if rid(d.get('currency_id')) and 'currency_id' in Expense._fields:
            vals['currency_id'] = self.currency(rid(d['currency_id'])).id
        if rid(d.get('vendor_id')) and 'vendor_id' in Expense._fields:
            vals['vendor_id'] = self.partner(rid(d['vendor_id']), create=True).id
        if d.get('tax_ids') and 'tax_ids' in Expense._fields:
            vals['tax_ids'] = [(6, 0, self.taxes(d['tax_ids']))]
        if rid(d.get('account_id')) and 'account_id' in Expense._fields:
            account = self.account(rid(d['account_id']))
            if account:
                vals['account_id'] = account.id

        # Amount fields (Odoo 19/20):
        #   total_amount_currency  → amount in the expense currency (currency_id)
        #   total_amount           → amount in company currency (company_currency_id)
        # When the product has a cost (product_has_cost), Odoo recomputes
        # total_amount_currency from quantity * price_unit.  We must therefore
        # also set price_unit (and unit_amount if present) from the source so
        # the compute does not overwrite the real expense amount with the
        # product's standard cost (which is often in company currency and
        # produces the wrong figure, e.g. 545.67 instead of 7,635,000).
        source_currency_total = d.get('total_amount_currency')
        source_total = d.get('total_amount')
        if source_total is None:
            source_total = d.get('amount_total')
        # Same currency as the company: writing another value in total_amount would
        # overwrite the amount typed on the receipt (130,000 became 9.19).
        if source_currency_total and rid(d.get('currency_id')) and \
                self.currency(rid(d['currency_id'])) == self.company.currency_id:
            source_total = source_currency_total

        unit_amount = d.get('unit_amount')
        if unit_amount is None:
            unit_amount = d.get('price_unit')

        # Prefer explicit unit amount; otherwise derive from totals.
        if unit_amount is None and source_currency_total is not None and quantity:
            unit_amount = source_currency_total / quantity
        if unit_amount is None and source_total is not None and quantity:
            unit_amount = source_total / quantity

        if source_currency_total is None and unit_amount is not None:
            source_currency_total = unit_amount * quantity
        if source_total is None and source_currency_total is not None:
            # Same-currency fallback; rate conversion is left to Odoo if currencies differ.
            source_total = source_currency_total

        if unit_amount is not None:
            if 'price_unit' in Expense._fields:
                vals['price_unit'] = unit_amount
            if 'unit_amount' in Expense._fields:
                vals['unit_amount'] = unit_amount

        if source_currency_total is not None and 'total_amount_currency' in Expense._fields:
            vals['total_amount_currency'] = source_currency_total
        if source_total is not None and 'total_amount' in Expense._fields:
            vals['total_amount'] = source_total

        # Preserve approval outcome where the target has the same approval states.
        source_approval = d.get('approval_state')
        if source_approval not in ('submitted', 'approved', 'refused'):
            source_state = d.get('state')
            source_approval = {
                'submitted': 'submitted',
                'approved': 'approved', 'done': 'approved', 'paid': 'approved',
                'posted': 'approved', 'in_payment': 'approved',
                'refused': 'refused',
            }.get(source_state)
        if source_approval and 'approval_state' in Expense._fields:
            allowed = Expense._fields['approval_state'].selection
            if callable(allowed):
                try:
                    allowed = allowed(Expense)
                except TypeError:
                    allowed = []
            allowed_values = {v for v, _label in allowed} if isinstance(allowed, (list, tuple)) else set()
            if source_approval in allowed_values:
                vals['approval_state'] = source_approval
        if d.get('approval_date') and 'approval_date' in Expense._fields:
            vals['approval_date'] = d['approval_date']

        # Do not recreate posted journal entries or payment transactions here.
        # Approval state can be retained, but finance settlement is not recreated.
        with self.env.cr.savepoint():
            rec = Expense.create(vals)
            # Re-apply amounts after create. Odoo's product_has_cost computes and
            # total_amount inverses can still rewrite totals during create when
            # the product carries a cost; a second write locks the source values.
            fix = {}
            if source_currency_total is not None and 'total_amount_currency' in Expense._fields:
                if float_compare(rec.total_amount_currency or 0.0, source_currency_total, precision_digits=2) != 0:
                    fix['total_amount_currency'] = source_currency_total
            if source_total is not None and 'total_amount' in Expense._fields:
                if float_compare(rec.total_amount or 0.0, source_total, precision_digits=2) != 0:
                    fix['total_amount'] = source_total
            if unit_amount is not None:
                if 'price_unit' in Expense._fields and float_compare(rec.price_unit or 0.0, unit_amount, precision_digits=6) != 0:
                    fix['price_unit'] = unit_amount
                if 'unit_amount' in Expense._fields and float_compare(getattr(rec, 'unit_amount', 0.0) or 0.0, unit_amount, precision_digits=6) != 0:
                    fix['unit_amount'] = unit_amount
            if fix:
                rec.write(fix)
        self._link('hr.expense', remote_id, rec)
        self.created += 1
        self._note(_('Expense created: %s', rec.display_name))
        if d.get('state') in ('paid', 'in_payment', 'posted', 'done'):
            self._warn(_('Source expense was %s; approval status was retained where possible, but its journal entry/payment was not recreated.', d.get('state')))
        self._apply_expense_taxes(d, rec)
        self._expense_attachments(remote_id, rec)
        status = 'warning' if self.warnings else 'success'
        return status, rec, '; '.join(self.notes) or _('Expense migrated')

    def _repair_expense_amount(self, remote_id, rec):
        """Expenses migrated earlier with the wrong total (not yet posted ones only)."""
        d = self.rc.read_one('hr.expense', remote_id, EXPENSE_READ)
        typed = d.get('total_amount_currency')
        if not typed or not rid(d.get('currency_id')):
            return
        currency = self.currency(rid(d['currency_id']))
        if currency == rec.currency_id and not currency.compare_amounts(rec.total_amount_currency, typed):
            return
        if rec.sudo().account_move_id:
            self._warn(_('Total of %s differs from Odoo 19 but it is already posted; not changed.',
                         rec.display_name))
            return
        vals = {'currency_id': currency.id, 'total_amount_currency': typed}
        if currency == rec.company_id.currency_id:
            vals['total_amount'] = typed
        rec.sudo().write(vals)
        self.created += 1
        self._note(_('Total corrected to %(c)s %(a)s', c=currency.name, a=typed))

    def _apply_expense_taxes(self, d, rec):
        """The expense has exactly the Odoo 19 taxes. 'No tax' must be written too, otherwise
        Odoo 20 fills in the default purchase tax of the product."""
        if 'tax_ids' not in d or 'tax_ids' not in rec._fields:
            return
        want = self.env['account.tax'].with_context(active_test=False).browse(self.taxes(d['tax_ids'] or []))
        have = rec.sudo().with_context(active_test=False).tax_ids
        if set(have.ids) == set(want.ids):
            return
        names = lambda recs: ', '.join(recs.mapped('name')) or _('no tax')
        if rec.sudo().account_move_id:
            self._warn(_('Expense %(e)s is already posted; tax not changed (Odoo 20: %(a)s, Odoo 19: %(b)s).',
                         e=rec.display_name, a=names(have), b=names(want)))
            return
        try:
            with self.env.cr.savepoint():
                rec.sudo().write({'tax_ids': [(6, 0, want.ids)]})
            self.created += 1
            self._note(_('Expense tax corrected: %(a)s -> %(b)s', a=names(have), b=names(want)))
        except Exception as exc:  # noqa
            self._warn(_('Could not set the tax of %(e)s: %(x)s', e=rec.display_name, x=exc))

    def _expense_attachments(self, remote_id, rec):
        if not self.cfg.copy_attachments:
            return
        try:
            with self.env.cr.savepoint():
                self._copy_attachments('hr.expense', remote_id, rec)
                # show the receipt in the preview beside the expense form
                if 'message_main_attachment_id' in rec._fields and not rec.sudo().message_main_attachment_id:
                    first = self.env['ir.attachment'].sudo().search(
                        [('res_model', '=', 'hr.expense'), ('res_id', '=', rec.id),
                         ('res_field', '=', False)], order='id', limit=1)
                    if first:
                        rec.sudo().message_main_attachment_id = first
        except Exception as exc:  # noqa
            self._warn(_('Expense attachments not fully copied: %s', exc))

    # ----------------------------------------------------------- sale order
    def _one_sale(self, remote_id):
        rc = self.rc
        so = rc.read_one('sale.order', remote_id, SO_READ + ['x_studio_job_number'] + self._extra_names('order'))
        self.last_name = so.get('name')
        SO = self.env['sale.order'].with_context(active_test=False)
        rlines = sorted(rc.read('sale.order.line', rids(so.get('order_line')), SOL_READ),
                        key=lambda l: (l.get('sequence') or 0, l['id']))
        order = self._mapped('sale.order', remote_id)
        new_order = False
        if not order:
            dup = SO.search([('name', '=', so['name']), ('company_id', '=', self.company.id)], limit=1)
            if dup:
                return 'skipped', dup, _('An order with this number already exists in Odoo 20 (not migrated by this tool); left untouched.')
            order = self._create_order(so, rlines)
            new_order = True
        line_map = {l['id']: self._mapped('sale.order.line', l['id']) for l in rlines}
        self._fill_header(order, so.get('x_studio_job_number'), order.order_line)
        # Fix currency on re-run when a wrong pricelist left INR on an SGD order (or similar).
        if rid(so.get('currency_id')):
            src_cur = self.currency(rid(so['currency_id']))
            if src_cur and order.currency_id != src_cur:
                try:
                    with self.env.cr.savepoint():
                        fix = {'currency_id': src_cur.id}
                        if 'pricelist_id' in order._fields and order.pricelist_id \
                                and order.pricelist_id.currency_id != src_cur:
                            P = self.env['product.pricelist'].with_context(active_test=False)
                            alt = P.search([
                                ('currency_id', '=', src_cur.id),
                                ('company_id', 'in', [False, self.company.id]),
                            ], limit=1)
                            if alt:
                                fix['pricelist_id'] = alt.id
                        if order.state in ('draft', 'sent'):
                            order.write(fix)
                        else:
                            self._set_confirmed_currency(so, order, src_cur, fix.get('pricelist_id'))
                        self.created += 1
                        self._note(_('SO %s currency corrected to %s', order.name, src_cur.name))
                except Exception as exc:  # noqa
                    self._warn(_('Could not fix currency on SO %s: %s', order.name, exc))
        if not new_order:
            try:
                with self.env.cr.savepoint():
                    self._add_missing_lines(order, rlines, line_map)
                    if self._apply_line_taxes(rlines, line_map):
                        self.created += 1
                    self._check_lines(order, rlines, line_map)
                    if abs((so.get('amount_total') or 0) - order.amount_total) > 0.05:
                        self._warn(_('Total differs: Odoo 19 %(a)s vs Odoo 20 %(b)s',
                                     a=so.get('amount_total'), b=order.amount_total))
            except Exception as exc:  # noqa
                self._warn(_('Could not re-apply taxes: %s', exc))
        self._docs = []
        for label, step in ((_('delivery orders'), self._pickings), (_('invoices'), self._invoices),
                            (_('attachments'), self._attachments_step)):
            try:
                with self.env.cr.savepoint():
                    step(so, order, line_map)
            except Exception as exc:  # noqa
                self._warn(_('%(l)s not fully migrated: %(e)s', l=label, e=exc))
        self._sync_sale_status(so, order, rlines, line_map)
        status = 'warning' if self.warnings else ('success' if (new_order or self.created) else 'skipped')
        return status, order, '; '.join(self.notes) or _('Already migrated')

    def _create_order(self, so, rlines):
        partner = self.partner(rid(so['partner_id']), create=self.cfg.create_missing)
        vals = {
            'name': so['name'], 'company_id': self.company.id, 'partner_id': partner.id,
            'date_order': so.get('date_order'), 'validity_date': so.get('validity_date') or False,
            'client_order_ref': so.get('client_order_ref') or False, 'origin': so.get('origin') or False,
            'note': so.get('note') or False, 'commitment_date': so.get('commitment_date') or False,
        }
        for f in ('partner_invoice_id', 'partner_shipping_id'):
            if rid(so.get(f)) and f in self.env['sale.order']._fields:
                vals[f] = self.partner(rid(so[f]), create=True).id
        if rid(so.get('user_id')):
            vals['user_id'] = self.user(rid(so['user_id'])).id
        if rid(so.get('payment_term_id')):
            vals['payment_term_id'] = self.payment_term(rid(so['payment_term_id'])).id
        source_currency = False
        if rid(so.get('currency_id')):
            source_currency = self.currency(rid(so['currency_id']))
            vals['currency_id'] = source_currency.id
        if rid(so.get('pricelist_id')) and 'pricelist_id' in self.env['sale.order']._fields:
            pl = self.pricelist(rid(so['pricelist_id']))
            vals['pricelist_id'] = pl.id
            # If mapped pricelist currency still differs, prefer a list in the SO currency.
            if source_currency and pl.currency_id != source_currency:
                P = self.env['product.pricelist'].with_context(active_test=False)
                alt = P.search([
                    ('currency_id', '=', source_currency.id),
                    ('company_id', 'in', [False, self.company.id]),
                ], limit=1)
                if alt:
                    vals['pricelist_id'] = alt.id
                    self._note(_('Pricelist %(a)s has %(c1)s; using %(b)s (%(c2)s) for SO %(n)s',
                                 a=pl.name, c1=pl.currency_id.name, b=alt.name,
                                 c2=source_currency.name, n=so.get('name')))
                else:
                    self._warn(_('SO %(n)s: pricelist %(p)s is %(c1)s but order is %(c2)s',
                                 n=so.get('name'), p=pl.name,
                                 c1=pl.currency_id.name, c2=source_currency.name))
        wh = self.warehouse(rid(so.get('warehouse_id')))
        if wh:
            vals['warehouse_id'] = wh.id
        vals.update(self._extra_vals('sale.order', so, self.cfg.extra_order_fields))
        vals['order_line'] = [(0, 0, self._sol_vals(l)) for l in rlines]
        vals.update(self._header_vals('sale.order', so.get('x_studio_job_number'), vals['order_line']))
        order = self.env['sale.order'].create(vals)
        # Pair by sequence (stable), not by DB id order — id sort often mis-pairs lines
        # and leaves maps empty → false "missing / exists only in Odoo 20" warnings.
        remote_sorted = sorted(rlines, key=lambda x: (x.get('sequence') or 0, x['id']))
        local_sorted = order.order_line.sorted(lambda l: (l.sequence, l.id))
        line_map_new = {}
        for rl, ll in zip(remote_sorted, local_sorted):
            self._link('sale.order.line', rl['id'], ll)
            line_map_new[rl['id']] = ll
        if len(remote_sorted) != len(local_sorted):
            self._relink_sol(rlines, order, line_map_new)
        self._link('sale.order', so['id'], order)
        self._apply_line_taxes(rlines, line_map_new)
        self._check_lines(order, rlines, line_map_new)
        # keep the original state, WITHOUT running confirmation (no auto delivery/invoice)
        write = {'state': so['state']}
        if so.get('locked') is not None and 'locked' in order._fields:
            write['locked'] = so['locked']
        # Force source currency again: pricelist related/compute can overwrite on create.
        if source_currency and order.currency_id != source_currency:
            write['currency_id'] = source_currency.id
            self._note(_('SO %s currency forced to %s (was %s)',
                         order.name, source_currency.name, order.currency_id.name))
        order.write(write)
        self.created += 1
        self._note(_('Sale order created %(n)s (state %(s)s)', n=order.name, s=order.state))
        if abs((so.get('amount_total') or 0) - order.amount_total) > 0.05:
            self._warn(_('Total differs: Odoo 19 %(a)s vs Odoo 20 %(b)s', a=so.get('amount_total'), b=order.amount_total))
        return order

    def _extra_names(self, kind):
        csv = self.cfg.extra_order_fields if kind == 'order' else self.cfg.extra_invoice_fields
        return [n.strip() for n in (csv or '').split(',') if n.strip()]

    def _extra_vals(self, model, remote_rec, csv):
        """Copy user-chosen custom fields (same technical name on both sides)."""
        vals = {}
        local = self.env[model]._fields
        rmodel = {'sale.order': 'sale.order', 'account.move': 'account.move'}[model]
        for n in [x.strip() for x in (csv or '').split(',') if x.strip()]:
            if n == 'x_studio_job_number' and 'job_number_id' in local:
                continue    # copied into job_number_id
            if n not in local:
                self._warn(_('Extra field %(f)s does not exist on %(m)s in Odoo 20', f=n, m=model))
                continue
            if n not in remote_rec:
                self._warn(_('Extra field %(f)s does not exist on %(m)s in Odoo 19', f=n, m=model))
                continue
            val, f = remote_rec[n], local[n]
            if f.type == 'many2one':
                if not rid(val):
                    continue
                if isinstance(val, (list, tuple)) and len(val) > 1:
                    name = val[1]
                else:
                    rel = self.rc.fields(rmodel)[n]['relation']
                    name = self.rc.read_one(rel, rid(val), ['display_name'])['display_name']
                found = self.env[f.comodel_name].name_search(name, operator='=', limit=1) \
                    or self.env[f.comodel_name].name_search(name, limit=1)
                if found:
                    vals[n] = found[0][0]
                else:
                    self._warn(_('Extra field %(f)s: "%(v)s" not found in Odoo 20', f=n, v=name))
            elif f.type in ('one2many', 'many2many', 'binary'):
                self._warn(_('Extra field %s has an unsupported type', n))
            elif val is not None:
                vals[n] = val
        return vals

    # ------------------------------------------------------------ attachments
    def _set_confirmed_currency(self, so, order, currency, pricelist_id):
        """Odoo does not allow a pricelist change on a confirmed order. The unit prices are already the
        Odoo 19 figures, so only the currency they are expressed in has to be corrected."""
        if rid(so.get('pricelist_id')):
            pricelist = self.pricelist(rid(so['pricelist_id']))
            if pricelist.currency_id == currency:
                pricelist_id = pricelist.id
        self.env.flush_all()
        self._sql('UPDATE sale_order SET currency_id=%s, pricelist_id=%s WHERE id=%s',
                  (currency.id, pricelist_id or None, order.id))
        self._sql('UPDATE sale_order_line SET currency_id=%s WHERE order_id=%s', (currency.id, order.id))
        self.env.invalidate_all()
        if 'currency_rate' in order._fields and order._fields['currency_rate'].store:
            self.env.add_to_compute(order._fields['currency_rate'], order)
        # totals are rounded with the currency, so work them out again
        self.env.add_to_compute(order.order_line._fields['price_subtotal'], order.order_line)
        self.env.add_to_compute(order._fields['amount_total'], order)
        self.env.flush_all()

    def _attachments_step(self, so, order, line_map):
        if not self.cfg.copy_attachments:
            return
        for rmodel, remote_id, rec in [('sale.order', so['id'], order)] + self._docs:
            try:
                with self.env.cr.savepoint():
                    self._copy_attachments(rmodel, remote_id, rec)
            except Exception as exc:  # noqa
                self._warn(_('Attachments of %(n)s not fully copied: %(e)s', n=rec.display_name, e=exc))

    def _file_owners(self, att_id):
        """Odoo 19 attachment ids linked to this Odoo 20 attachment."""
        return self.Map.search([('config_id', '=', self.cfg.id), ('remote_model', '=', 'ir.attachment'),
                                ('local_id', '=', att_id)]).mapped('remote_id')

    def _file_done(self, remote_att_id, rec):
        """True only if this Odoo 19 file has its own copy on this record."""
        att = self._mapped('ir.attachment', remote_att_id)
        if not att or att.sudo().res_model != rec._name or att.sudo().res_id != rec.id:
            return False
        return remote_att_id == min(self._file_owners(att.id))   # twins sharing one copy: redo the others

    def _free_file(self, found, remote_att_id):
        """An existing identical file not already standing for another Odoo 19 file."""
        return found.filtered(lambda a: not set(self._file_owners(a.id)) - {remote_att_id})[:1]

    def _copy_attachments(self, rmodel, remote_id, rec):
        rc = self.rc
        dom = [('res_model', '=', rmodel), ('res_id', '=', remote_id), ('type', '=', 'binary')]
        if rmodel == 'account.move':   # also the generated invoice PDF
            dom += ['|', ('res_field', '=', False), ('res_field', '=', 'invoice_pdf_report_file')]
        else:
            dom += [('res_field', '=', False)]
        ids = rc.search('ir.attachment', dom)
        if not ids:
            return
        limit = (self.cfg.attachment_max_mb or 10) * 1024 * 1024
        Att = self.env['ir.attachment']
        if rmodel == 'hr.expense':
            # Odoo lets only the employee or an expense editor add files to an approved expense;
            # the migration copies history, so only the file itself is written with sudo
            Att = Att.sudo()
        copied = 0
        for a in rc.read('ir.attachment', ids, ['name', 'mimetype', 'file_size', 'description']):
            if self._file_done(a['id'], rec):
                continue
            if (a.get('file_size') or 0) > limit:
                self._warn(_('File %(f)s skipped: larger than %(m)s MB', f=a['name'], m=self.cfg.attachment_max_mb))
                continue
            datas = rc.read_one('ir.attachment', a['id'], ['datas']).get('datas') or ''
            if not datas and a.get('file_size'):
                self._warn(_('File %s cannot be read from Odoo 19, not copied', a['name']))
                continue
            content = base64.b64decode(datas)
            there = self._free_file(Att.search([
                ('res_model', '=', rec._name), ('res_id', '=', rec.id), ('res_field', '=', False),
                ('name', '=', a['name']), ('checksum', '=', hashlib.sha1(content).hexdigest())]), a['id'])
            if there:
                self._link('ir.attachment', a['id'], there)
                continue
            new = Att.create({'name': a['name'], 'raw': content, 'mimetype': a.get('mimetype') or False,
                              'description': a.get('description') or False, 'type': 'binary',
                              'res_model': rec._name, 'res_id': rec.id})
            self._link('ir.attachment', a['id'], new)
            copied += 1
        if copied:
            self.created += 1
            self._note(_('%(n)s file(s) attached to %(r)s', n=copied, r=rec.display_name))

    # ------------------------------------------- tax repair on a re-run (same rule as expenses)
    def _apply_move_taxes(self, rlines, move, by_position=False):
        """Draft invoice / bill: give each migrated line exactly the Odoo 19 taxes. Posted entries are
        only reported, because changing them would undo posting and payment reconciliation."""
        product = [l for l in rlines if (l.get('display_type') or 'product') == 'product']
        pairs = [(l, self._mapped('account.move.line', l['id'])) for l in product]
        pairs = [(l, ll) for l, ll in pairs if ll and ll.move_id == move]
        if not pairs and by_position:     # customer invoice lines are not in the ID map
            local = move.invoice_line_ids.sorted('id')
            if len(local) == len(rlines):
                pairs = [(l, ll) for l, ll in zip(rlines, local)
                         if (l.get('display_type') or 'product') == 'product' and ll.display_type == 'product'
                         and float_compare(l.get('quantity') or 0.0, ll.quantity, precision_digits=4) == 0
                         and float_compare(l.get('price_unit') or 0.0, ll.price_unit, precision_digits=4) == 0]
        wrong = []
        for l, ll in pairs:
            if 'tax_ids' not in l:
                continue
            want = set(self.taxes(l['tax_ids'] or []))
            if want != set(ll.with_context(active_test=False).tax_ids.ids):
                wrong.append((1, ll.id, {'tax_ids': [(6, 0, list(want))]}))
        if not wrong:
            return
        label = move.name if move.name not in (False, '/') else '#%s' % move.id
        if move.state == 'posted' and self.cfg.fix_posted_tax:
            self._fix_posted_tax(move, {'invoice_line_ids': wrong})
            return
        if move.state == 'cancel':
            self._note(_('%s is cancelled: tax left as it is', label))
            return
        if move.state != 'draft':
            self._warn(_('%(m)s is %(s)s: tax differs from Odoo 19 on %(n)s line(s), not changed.',
                         m=label, s=move.state, n=len(wrong)))
            return
        try:
            with self.env.cr.savepoint():
                move.write({'invoice_line_ids': wrong})
            self.created += 1
            self._note(_('Tax corrected on %(n)s line(s) of %(m)s', n=len(wrong), m=label))
        except Exception as exc:  # noqa
            self._warn(_('Could not correct the tax of %(m)s: %(e)s', m=label, e=exc))

    def _fix_posted_tax(self, move, vals):
        """Reset to draft, correct the taxes, post again and restore the reconciliation.
        All in one savepoint: if any step is refused, the entry stays exactly as it was."""
        name, date, old_total = move.name, move.date, move.amount_total

        def open_lines():
            return move.line_ids.filtered(
                lambda l: l.account_id.account_type in ('asset_receivable', 'liability_payable'))

        try:
            with self.env.cr.savepoint():
                lines = open_lines()
                others = (lines.matched_debit_ids.debit_move_id | lines.matched_credit_ids.credit_move_id) - lines
                # exchange difference entries are reversed on unreconcile and made again on reconcile
                others = others.filtered(
                    lambda l: l.journal_id != self.company.currency_exchange_journal_id)
                pays = move.matched_payment_ids if 'matched_payment_ids' in move._fields else False
                move.button_draft()
                move.write(vals)
                temporary = 'job_number_id' in move._fields and not move.job_number_id
                try:
                    with self.env.cr.savepoint():
                        move.action_post()
                    temporary = False
                except Exception:  # noqa
                    if not temporary:
                        raise
                    move.write({'job_number_id': self._temp_job_number().id})
                    move.action_post()
                if temporary:
                    move.write({'job_number_id': False})
                # never accept a new number or accounting date (locked periods move the date)
                if move.state != 'posted' or move.name != name or move.date != date:
                    raise UserError(_('Posting again would change the number or date (locked period?).'))
                if others:
                    (open_lines() + others).filtered(lambda l: not l.reconciled).reconcile()
                if pays:
                    move.write({'matched_payment_ids': [(6, 0, pays.ids)]})
            self.created += 1
            self._note(_('Tax corrected on posted %(m)s: total %(a)s -> %(b)s, payments reconciled again',
                         m=name, a=old_total, b=move.amount_total))
        except Exception as exc:  # noqa
            self.env.invalidate_all()
            self._warn(_('Tax of posted %(m)s could not be corrected, left unchanged: %(e)s', m=name, e=exc))

    def _match_total(self, m, move):
        """Small rounding difference (up to 1.00): make the total equal to Odoo 19."""
        if m.get('state') != 'posted' or move.state == 'cancel':
            return
        diff = move.currency_id.round((m.get('amount_total') or 0.0) - move.amount_total)
        if move.currency_id.is_zero(diff) or abs(diff) > 1.0:
            return      # bigger differences are real ones and stay reported
        sign = move.direction_sign
        ids = self.rc.search('account.move.line', [('move_id', '=', m['id']), ('display_type', '=', 'tax')])
        remote_tax = sign * sum(l.get('amount_currency') or 0.0 for l in
                                self.rc.read('account.move.line', ids, ['amount_currency']))
        tax_lines = move.line_ids.filtered(lambda l: l.display_type == 'tax')
        if tax_lines and move.currency_id.is_zero(remote_tax - sign * sum(tax_lines.mapped('amount_currency')) - diff):
            line = max(tax_lines, key=lambda l: abs(l.amount_currency))     # the tax itself was rounded
            vals = {'line_ids': [(1, line.id, {'amount_currency': line.amount_currency + sign * diff})]}
        else:                                                              # total was rounded
            vals = {'invoice_line_ids': [(0, 0, {'name': 'Rounding', 'quantity': 1.0, 'price_unit': diff,
                                                  'tax_ids': [(6, 0, [])]})]}
        if move.state == 'posted':
            if self.cfg.fix_posted_tax:
                self._fix_posted_tax(move, vals)
            return
        try:
            with self.env.cr.savepoint():
                move.write(vals)
            self.created += 1
            self._note(_('Rounding %(d)s applied to %(m)s', d=diff, m=move.name))
        except Exception as exc:  # noqa
            self._warn(_('Could not apply the rounding of %(m)s: %(e)s', m=move.name, e=exc))

    def _apply_po_taxes(self, rlines, line_map):
        """Existing purchase order: only the taxes are corrected, never quantity or price."""
        tax_f = self.lf('purchase.order.line', 'tax_ids', 'taxes_id')
        fixed = 0
        for l in rlines:
            ll = line_map.get(l['id'])
            if not ll or l.get('display_type') or not ('tax_ids' in l or 'taxes_id' in l):
                continue
            want = set(self.taxes(l.get('tax_ids') or l.get('taxes_id')))
            if want != set(ll.with_context(active_test=False)[tax_f].ids):
                ll.write({tax_f: [(6, 0, list(want))]})
                fixed += 1
        if fixed:
            self.created += 1
            self._note(_('Purchase taxes corrected on %s line(s)', fixed))

    def _line_tax_ids(self, l):
        return self.taxes(l.get('tax_ids') or l.get('tax_id'))

    def _apply_line_taxes(self, rlines, line_map):
        """Make sure every order line carries the Odoo 19 taxes (Odoo may recompute taxes from the product)."""
        tax_f = self.lf('sale.order.line', 'tax_ids', 'tax_id')
        fixed, names = 0, set()
        for l in rlines:
            ll = line_map.get(l['id'])
            if not ll or l.get('display_type'):
                continue
            want = set(self._line_tax_ids(l))
            names.update('%s (%s)' % (t.name, t.amount) for t in self.env['account.tax'].browse(list(want)))
            if want != set(ll[tax_f].ids):
                ll.write({tax_f: [(6, 0, list(want))]})
                fixed += 1
        if fixed:
            self._note(_('Taxes re-applied on %(n)s line(s): %(t)s', n=fixed, t=', '.join(sorted(names))))
        elif names:
            self._note(_('Taxes: %s', ', '.join(sorted(names))))
        return fixed

    def _relink_sol(self, rlines, order, line_map):
        """When map is incomplete (wrong zip on create, or order already existed), match
        Odoo 19 lines to Odoo 20 lines by sequence + product + name and write the map."""
        used = self.env['sale.order.line']
        for rid_key, line in list(line_map.items()):
            if line:
                used |= line
        free = order.order_line.sorted(lambda l: (l.sequence, l.id))
        for l in sorted(rlines, key=lambda x: (x.get('sequence') or 0, x['id'])):
            if line_map.get(l['id']):
                continue
            label = (l.get('name') or '').strip()
            seq = l.get('sequence') or 10
            prod = self.product(rid(l.get('product_id')), create=False) if rid(l.get('product_id')) else False
            candidates = free - used
            # 1) same sequence + product
            pick = candidates.filtered(
                lambda x, s=seq, p=prod: x.sequence == s and (not p or x.product_id == p))
            # 2) same product + similar name
            if not pick and prod:
                pick = candidates.filtered(lambda x, p=prod: x.product_id == p)
            # 3) same name (first line of description)
            if not pick and label:
                first = label.split('\n')[0][:60]
                pick = candidates.filtered(
                    lambda x, n=first: ((x.name or '').split('\n')[0][:60] == n))
            # 4) same sequence only
            if not pick:
                pick = candidates.filtered(lambda x, s=seq: x.sequence == s and not x.display_type)
            if pick:
                line = pick[0]
                self._link('sale.order.line', l['id'], line)
                line_map[l['id']] = line
                used |= line
                self._note(_('Line mapped: "%s" (seq %s)', (label or '/')[:40], seq))

    def _check_lines(self, order, rlines, line_map):
        """Put back the Odoo 19 price / discount, then name the lines that still differ."""
        # Repair missing line maps before comparing (avoids false "missing / only in 20").
        if any(not line_map.get(l['id']) for l in rlines if not l.get('display_type')):
            self._relink_sol(rlines, order, line_map)
        differs, matched = [], self.env['sale.order.line']
        for l in rlines:
            line = line_map.get(l['id'])
            if l.get('display_type'):
                if line:
                    matched |= line
                continue
            label = (l.get('name') or '/').split('\n')[0][:40]
            if not line:
                differs.append('"%s" is missing in Odoo 20' % label)
                continue
            matched |= line
            fix = {f: l.get(f) or 0.0 for f in ('price_unit', 'discount')
                   if float_compare(line[f], l.get(f) or 0.0, precision_digits=4) != 0}
            if fix:
                try:
                    with self.env.cr.savepoint():
                        line.write(fix)
                    self.created += 1
                    self._note(_('Price / discount restored on "%s"', label))
                except Exception as exc:  # noqa
                    self._warn(_('Could not restore the price of "%(l)s": %(e)s', l=label, e=exc))
            if l.get('price_subtotal') is not None and \
                    abs(line.price_subtotal - (l['price_subtotal'] or 0.0)) > 0.05:
                differs.append('"%s": Odoo 19 qty %s = %s, Odoo 20 qty %s = %s' % (
                    label, l.get('product_uom_qty'), l['price_subtotal'],
                    line.product_uom_qty, line.price_subtotal))
        differs += ['"%s" (%s) exists only in Odoo 20' % ((x.name or '/').split('\n')[0][:40], x.price_subtotal)
                    for x in order.order_line - matched if not x.display_type and x.price_subtotal]
        if differs:
            self._warn(_('Lines of %(o)s that differ: %(l)s', o=order.name, l='; '.join(differs[:6])))

    def _add_missing_lines(self, order, rlines, line_map):
        if any(not line_map.get(l['id']) for l in rlines):
            self._relink_sol(rlines, order, line_map)    # first pair what is already there
        for l in rlines:
            if line_map.get(l['id']):
                continue
            label = (l.get('name') or '/').split('\n')[0][:40]
            try:
                with self.env.cr.savepoint():
                    # no procurement: the Odoo 19 deliveries are migrated separately
                    line = self.env['sale.order.line'].with_context(skip_procurement=True).create(
                        dict(self._sol_vals(l), order_id=order.id))
                    self._link('sale.order.line', l['id'], line)
                line_map[l['id']] = line
                self.created += 1
                self._note(_('Missing line added: %s', label))
            except Exception as exc:  # noqa
                self.cache.pop(('sale.order.line', l['id']), None)
                self._warn(_('Could not add line "%(l)s": %(e)s', l=label, e=exc))

    def _sol_vals(self, l):
        vals = {'sequence': l.get('sequence') or 10, 'name': l.get('name') or '/',
                'display_type': l.get('display_type') or False}
        if vals['display_type']:
            return vals
        prod = self.product(rid(l.get('product_id')), create=self.cfg.create_missing)
        if prod:
            vals['product_id'] = prod.id
        vals.update(product_uom_qty=l.get('product_uom_qty') or 0.0, price_unit=l.get('price_unit') or 0.0,
                    discount=l.get('discount') or 0.0)
        tax_f = self.lf('sale.order.line', 'tax_ids', 'tax_id')
        vals[tax_f] = [(6, 0, self.taxes(l.get('tax_ids') or l.get('tax_id')))]
        uom_f = self.lf('sale.order.line', 'product_uom_id', 'product_uom')
        ruom = rid(l.get('product_uom_id') or l.get('product_uom'))
        if ruom:
            vals[uom_f] = self.uom(ruom).id
        return vals

    def _sync_sale_status(self, so, order, rlines, line_map):
        for l in rlines:
            ll = line_map.get(l['id'])
            if ll and l.get('qty_delivered') is not None:
                self._sql('UPDATE sale_order_line SET qty_delivered=%s WHERE id=%s', (l['qty_delivered'], ll.id))
        if so.get('invoice_status'):
            self._sql('UPDATE sale_order SET invoice_status=%s WHERE id=%s', (so['invoice_status'], order.id))
        # Force header state from Odoo 19 (cancel / draft / sent / sale). Direct write is
        # blocked by workflow; SQL keeps historical status without side effects.
        src_state = so.get('state') or ''
        if src_state == 'canceled':
            src_state = 'cancel'
        if so.get('date_order') and str(order.date_order or '')[:19] != so['date_order'][:19]:
            self._sql('UPDATE sale_order SET date_order=%s WHERE id=%s', (so['date_order'], order.id))
            self.created += 1
            self._note(_('SO %(n)s order date set to %(d)s', n=order.name, d=so['date_order'][:10]))
        if src_state and order.state != src_state:
            old_state = order.state
            try:
                self._sql('UPDATE sale_order SET state=%s WHERE id=%s', (src_state, order.id))
                order.invalidate_recordset(['state'])
                self.created += 1
                self._note(_('SO %s status set to %s (was %s)', order.name, src_state, old_state))
            except Exception as exc:  # noqa
                self._warn(_('Could not set SO %s status to %s: %s', order.name, src_state, exc))

    # ------------------------------------------------------- delivery orders
    def _picking_type(self, code, warehouse):
        PT = self.env['stock.picking.type']
        dom = [('company_id', '=', self.company.id), ('code', '=', code)]
        pt = PT.search(dom + [('warehouse_id', '=', warehouse.id)], limit=1) if warehouse else PT.browse()
        pt = pt or PT.search(dom, limit=1)
        if not pt:
            raise UserError(_('No %s operation type in Odoo 20.', code))
        return pt

    def _reference_link(self, order):
        """Odoo 19 used procurement.group, Odoo 20 uses stock.reference: detect which one exists and
        which fields of stock.picking / stock.move point to it. Never blocks the delivery migration."""
        gmodel = next((m for m in ('stock.reference', 'procurement.group') if m in self.env), None)
        if not gmodel:
            return {}, {}
        G = self.env[gmodel]
        try:
            with self.env.cr.savepoint():
                grp = G.browse()
                if 'sale_id' in G._fields:
                    grp = G.search([('sale_id', '=', order.id)], limit=1)
                elif 'name' in G._fields:
                    grp = G.search([('name', '=', order.name)], limit=1)
                if not grp:
                    vals = {'name': order.name, 'sale_id': order.id,
                            'partner_id': order.partner_shipping_id.id}
                    grp = G.create({k: v for k, v in vals.items() if k in G._fields})

                def link(model):
                    out = {}
                    for fname, f in self.env[model]._fields.items():
                        if getattr(f, 'comodel_name', None) == gmodel and f.type in ('many2one', 'many2many') \
                                and not f.compute and f.store:
                            out[fname] = grp.id if f.type == 'many2one' else [(4, grp.id)]
                            break
                    return out
                return link('stock.picking'), link('stock.move')
        except Exception as exc:  # noqa
            self._warn(_('Could not link deliveries to the sale order reference (%(m)s): %(e)s', m=gmodel, e=exc))
            return {}, {}

    def _pickings(self, so, order, line_map):
        rc = self.rc
        ids = rc.search('stock.picking', [('origin', '=', so['name']), ('company_id', '=', self.rcid)])
        if not ids:
            return
        Picking = self.env['stock.picking']
        group_vals_pick, group_vals_move = self._reference_link(order)
        mv_f = self.lf('stock.picking', 'move_ids', 'move_ids_without_package')
        uom_f = self.lf('stock.move', 'product_uom', 'product_uom_id')
        for p in rc.read('stock.picking', ids, PICK_READ):
            # Resolve delivery partner from source (prefer picking partner, then SO shipping).
            src_partner = False
            if rid(p.get('partner_id')):
                src_partner = self.partner(rid(p['partner_id']), create=True)
            if not src_partner:
                src_partner = order.partner_shipping_id or order.partner_id

            hit = self._mapped('stock.picking', p['id'])
            if hit:
                # Correct partner on already-migrated deliveries.
                if src_partner and hit.partner_id != src_partner:
                    try:
                        hit.write({'partner_id': src_partner.id})
                        self._note(_('Delivery %s partner set to %s', hit.name, src_partner.display_name))
                    except Exception as exc:  # noqa
                        self._warn(_('Could not set partner on delivery %s: %s', hit.name, exc))
                self._docs.append(('stock.picking', p['id'], hit))
                continue
            dup = Picking.search([('name', '=', p['name']), ('company_id', '=', self.company.id)], limit=1)
            if dup:
                self._link('stock.picking', p['id'], dup)
                if src_partner and dup.partner_id != src_partner:
                    try:
                        dup.write({'partner_id': src_partner.id})
                        self._note(_('Delivery %s partner set to %s', dup.name, src_partner.display_name))
                    except Exception as exc:  # noqa
                        self._warn(_('Could not set partner on delivery %s: %s', dup.name, exc))
                self._docs.append(('stock.picking', p['id'], dup))
                self._note(_('Delivery %s already exists, linked', p['name']))
                continue
            ptype = self._picking_type(p.get('picking_type_code') or 'outgoing', order.warehouse_id)
            rmoves = rc.read('stock.move', rids(p.get('move_ids') or p.get('move_ids_without_package')), MOVE_READ)
            mvals = []
            for m in rmoves:
                prod = self.product(rid(m.get('product_id')), create=True)
                ll = line_map.get(rid(m.get('sale_line_id')))
                mv = {'name': m.get('description_picking') or m.get('name') or prod.display_name,
                      'product_id': prod.id, 'product_uom_qty': m.get('product_uom_qty') or 0.0,
                      uom_f: self.uom(rid(m['product_uom'])).id if rid(m.get('product_uom')) else prod.uom_id.id,
                      'location_id': ptype.default_location_src_id.id,
                      'location_dest_id': ptype.default_location_dest_id.id,
                      'company_id': self.company.id}
                if ll:
                    mv['sale_line_id'] = ll.id
                mv.update(group_vals_move)
                mv = {k: v for k, v in mv.items() if k in self.env['stock.move']._fields}
                mvals.append(mv)
            vals = {'name': p['name'], 'picking_type_id': ptype.id, 'origin': order.name,
                    'partner_id': src_partner.id if src_partner else False,
                    'location_id': ptype.default_location_src_id.id,
                    'location_dest_id': ptype.default_location_dest_id.id,
                    'scheduled_date': p.get('scheduled_date'), 'company_id': self.company.id,
                    mv_f: [(0, 0, mv) for mv in mvals]}
            vals.update(group_vals_pick)
            vals = {k: v for k, v in vals.items() if k in Picking._fields}
            picking = Picking.create(vals)
            # Historical document: set states directly, NO stock move lines / quants are created.
            for rm, lm in zip(rmoves, picking[mv_f].sorted('id')):
                done = rm.get('state') == 'done'
                self._sql('UPDATE stock_move SET state=%s, quantity=%s, picked=%s, date=COALESCE(%s, date) WHERE id=%s',
                          (rm.get('state') or 'draft', (rm.get('quantity') or 0.0) if done else 0.0, done,
                           rm.get('date') or None, lm.id))
            self._sql('UPDATE stock_picking SET state=%s, date_done=%s, date_deadline=%s WHERE id=%s',
                      (p.get('state') or 'draft', p.get('date_done') or None, p.get('date_deadline') or None, picking.id))
            self._link('stock.picking', p['id'], picking)
            self._docs.append(('stock.picking', p['id'], picking))
            self.created += 1
            self._note(_('Delivery created %(n)s (state %(s)s, no stock impact)', n=picking.name, s=p.get('state')))

    # --------------------------------------------------------------- invoices
    def _invoices(self, so, order, line_map):
        rc = self.rc
        inv_ids = rids(so.get('invoice_ids'))
        if not inv_ids:
            return
        for m in sorted(rc.read('account.move', inv_ids, INV_READ + self._extra_names('invoice')),
                        key=lambda x: x['id']):
            if m.get('move_type') not in ('out_invoice', 'out_refund'):
                continue
            before = len(self._docs)
            try:     # one invoice that Odoo refuses must not stop the others
                with self.env.cr.savepoint():
                    self._order_invoice(so, order, line_map, m)
            except Exception as exc:  # noqa
                del self._docs[before:]
                self.memo.clear()
                self._warn(_('Invoice %(n)s not migrated: %(e)s', n=m.get('name'), e=exc))

    def _order_invoice(self, so, order, line_map, m):
        Move = self.env['account.move']
        # an invoice without its own job number takes the one of its sale order
        if not m.get('x_studio_job_number'):
            m['x_studio_job_number'] = so.get('x_studio_job_number') or (
                'job_number_id' in order._fields and order.job_number_id.name)
        move = self._mapped('account.move', m['id'])
        if move:
            self._fill_header(move, m.get('x_studio_job_number'), move.invoice_line_ids)
            rlines = sorted(self.rc.read('account.move.line', rids(m.get('invoice_line_ids')), AML_READ),
                            key=lambda l: (l.get('sequence') or 0, l['id']))
            if move.state == 'cancel' and m.get('state') == 'posted' and self.cfg.fix_posted_tax:
                try:
                    with self.env.cr.savepoint():
                        move.button_draft()
                    self.created += 1
                    self._note(_('%s is posted in Odoo 19: reopened', move.name))
                except Exception as exc:  # noqa
                    self._warn(_('Could not reopen %(n)s: %(e)s', n=move.name, e=exc))
            self._apply_move_taxes(rlines, move, by_position=True)
            if move.state == 'draft' and m.get('state') == 'posted':
                self._post_draft(m, move)
            self._match_total(m, move)
            self._docs.append(('account.move', m['id'], move))
            try:
                with self.env.cr.savepoint():
                    self._payments(m, move)
            except Exception as exc:  # noqa
                self._warn(_('Payments of %(n)s not migrated: %(e)s', n=move.name, e=exc))
            return
        if m.get('state') == 'posted' and m.get('name'):
            dup = Move.search([('name', '=', m['name']), ('company_id', '=', self.company.id),
                               ('move_type', '=', m['move_type'])], limit=1)
            if dup:
                self._link('account.move', m['id'], dup)
                self._docs.append(('account.move', m['id'], dup))
                self._note(_('Invoice %s already exists, linked', m['name']))
                # Still migrate payments / reconciliation on re-run.
                try:
                    with self.env.cr.savepoint():
                        self._payments(m, dup)
                except Exception as exc:  # noqa
                    self._warn(_('Payments of %(n)s not migrated: %(e)s', n=dup.name, e=exc))
                return
        move = self._create_invoice(m, line_map)
        self._match_total(m, move)
        self._docs.append(('account.move', m['id'], move))
        try:
            with self.env.cr.savepoint():
                self._payments(m, move)
        except Exception as exc:  # noqa
            self._warn(_('Payments of %(n)s not migrated: %(e)s', n=move.name, e=exc))

    def _tax_country_hint(self, commands, tax_field):
        """Which tax does not match the company's fiscal country."""
        ids = [i for c in commands for cmd in c[2].get(tax_field, []) for i in cmd[2]]
        taxes = self.env['account.tax'].with_context(active_test=False).browse(ids)
        taxes |= taxes.children_tax_ids
        expected = self.company.account_fiscal_country_id
        wrong = taxes.filtered(lambda t: t.country_id != expected)
        if not wrong:
            return ''
        return ' -> Company %s has fiscal country %s, but: %s' % (
            self.company.name, expected.name or 'not set',
            ', '.join('tax "%s" is for %s' % (t.name, t.country_id.name) for t in wrong))

    # ------------------------------------------- header job number / product
    def _header_vals(self, model, job_value, commands):
        """Header job number, and header product = product of the first product line."""
        fields_ = self.env[model]._fields
        vals = {}
        if job_value and 'job_number_id' in fields_:
            vals['job_number_id'] = self.job_number(job_value).id
        lines = sorted((c[2] for c in commands if c[2].get('product_id')), key=lambda v: v.get('sequence') or 0)
        if lines and 'product_id' in fields_:
            vals['product_id'] = self._header_product(model, self.env['product.product'].browse(lines[0]['product_id']))
        return vals

    def _header_product(self, model, product):
        if self.env[model]._fields['product_id'].comodel_name == 'product.template':
            return product.product_tmpl_id.id
        return product.id

    def _fill_header(self, record, job_value, lines):
        """Records migrated earlier: fill only the empty header fields."""
        vals = {}
        if job_value and 'job_number_id' in record._fields and not record.job_number_id:
            vals['job_number_id'] = self.job_number(job_value).id
        first = lines.filtered('product_id').sorted(lambda l: (l.sequence, l.id))[:1]
        if first and 'product_id' in record._fields and not record.product_id:
            vals['product_id'] = self._header_product(record._name, first.product_id)
        if vals:
            record.write(vals)
            self.created += 1
            self._note(_('Job number / header product filled on %s', record.display_name))

    def _temp_job_number(self):
        """Placeholder job number, only so that a document without one can be posted."""
        return self.job_number('MIGRATION-TEMP')

    def _post_draft(self, m, move):
        """Invoice left in draft by an earlier run: fill the job number and post it.
        If the source has no job number, use a temporary one, post, then clear it."""
        clear_job_after_post = False
        if 'job_number_id' in move._fields and not move.job_number_id:
            job = self.job_number(m.get('x_studio_job_number'))
            if not job:
                job = self._temp_job_number()
                clear_job_after_post = True
                self._note(_(
                    'Missing source Job Number on invoice %s; posted with temporary job %s then cleared.',
                    m.get('name'), job.display_name if job else ''))
            if job:
                move.job_number_id = job
        try:
            with self.env.cr.savepoint():
                move.action_post()
            if clear_job_after_post and 'job_number_id' in move._fields and move.job_number_id:
                try:
                    move.write({'job_number_id': False})
                except Exception:  # noqa
                    # Some setups lock the field on posted moves; leave the temp value.
                    self._warn(_('Could not clear temporary Job Number on posted invoice %s.', m.get('name')))
            self.created += 1
            self._note(_('Invoice posted: %s', move.name))
        except Exception as exc:  # noqa
            self._warn(_('Could not post invoice %s: %s. Left as draft.', m.get('name'), exc))

    def _create_invoice(self, m, line_map):
        rc = self.rc
        partner = self.partner(rid(m.get('partner_id')), create=True)
        lines = sorted(rc.read('account.move.line', rids(m.get('invoice_line_ids')), AML_READ),
                       key=lambda l: (l.get('sequence') or 0, l['id']))
        tax_f = self.lf('account.move.line', 'tax_ids', 'tax_id')
        lvals = []
        for l in lines:
            lv = {'sequence': l.get('sequence') or 10, 'name': l.get('name') or '/',
                  'display_type': l.get('display_type') or 'product'}
            if lv['display_type'] == 'product':
                prod = self.product(rid(l.get('product_id')), create=True)
                if prod:
                    lv['product_id'] = prod.id
                lv.update(quantity=l.get('quantity') or 0.0, price_unit=l.get('price_unit') or 0.0,
                          discount=l.get('discount') or 0.0)
                lv[tax_f] = [(6, 0, self.taxes(l.get('tax_ids')))]
                if rid(l.get('product_uom_id')):
                    lv['product_uom_id'] = self.uom(rid(l['product_uom_id'])).id
                acc = self.account(rid(l.get('account_id')))
                if acc:
                    lv['account_id'] = acc.id
                sols = [line_map[i].id for i in rids(l.get('sale_line_ids')) if line_map.get(i)]
                if sols:
                    lv['sale_line_ids'] = [(6, 0, sols)]
            lvals.append((0, 0, lv))
        vals = {
            'move_type': m['move_type'], 'partner_id': partner.id, 'company_id': self.company.id,
            'invoice_date': m.get('invoice_date') or False, 'date': m.get('date') or m.get('invoice_date'),
            'ref': m.get('ref') or False, 'payment_reference': m.get('payment_reference') or False,
            'invoice_origin': m.get('invoice_origin') or False, 'narration': m.get('narration') or False,
            'journal_id': self.journal(rid(m['journal_id'])).id,
            'invoice_line_ids': lvals,
        }
        if rid(m.get('currency_id')):
            vals['currency_id'] = self.currency(rid(m['currency_id'])).id
        if rid(m.get('invoice_payment_term_id')):
            vals['invoice_payment_term_id'] = self.payment_term(rid(m['invoice_payment_term_id'])).id
        else:
            vals['invoice_date_due'] = m.get('invoice_date_due') or False
        if rid(m.get('invoice_user_id')):
            vals['invoice_user_id'] = self.user(rid(m['invoice_user_id'])).id
        vals.update(self._extra_vals('account.move', m, self.cfg.extra_invoice_fields))
        clear_job_after_post = False
        if 'job_number_id' in self.env['account.move']._fields:
            job = self.job_number(m.get('x_studio_job_number'))
            if job:
                vals['job_number_id'] = job.id
            elif m.get('state') == 'posted':
                # Source has no job number but invoice must post: use any temp job, clear after post.
                job = self._temp_job_number()
                if job:
                    vals['job_number_id'] = job.id
                    clear_job_after_post = True
                    self._note(_(
                        'Missing source Job Number on invoice %s; posting with temporary job %s then clearing it.',
                        m.get('name'), job.display_name))
                else:
                    self._warn(_('Missing source Job Number on invoice %s and no analytic account available; keeping draft.', m.get('name')))
        else:
            raise UserError(_('Destination field job_number_id is missing.'))
        vals.update(self._header_vals('account.move', False, lvals))
        try:
            with self.env.cr.savepoint():
                move = self.env['account.move'].create(vals)
        except ValidationError as exc:
            raise UserError('%s%s' % (exc, self._tax_country_hint(lvals, tax_f)))

        # Force the original name as early as possible (before posting)
        source_name = m.get('name')
        if source_name and source_name != '/':
            # Check if this exact name already exists
            existing = self.env['account.move'].search([
                ('name', '=', source_name),
                ('company_id', '=', self.company.id),
                ('move_type', '=', m['move_type']),
            ], limit=1)
            if existing and existing.id != move.id:
                # Name already taken → leave draft and warn
                self._warn(_('Invoice name %s already exists. Left as draft.', source_name))
                self._link('account.move', m['id'], move)
                self.created += 1
                self._note(_('Invoice created as draft (name conflict): %s', move.name))
                return move

            # Force the name via SQL while still in draft
            self._sql('UPDATE account_move SET name=%s WHERE id=%s', (source_name, move.id))
            move.invalidate_recordset(['name'])

        state = m.get('state')
        # Post when source was posted. Job number is set above (real or temporary).
        if state == 'posted' and (not hasattr(move, 'job_number_id') or move.job_number_id or 'job_number_id' not in move._fields):
            try:
                move.action_post()
                if clear_job_after_post and 'job_number_id' in move._fields and move.job_number_id:
                    try:
                        move.write({'job_number_id': False})
                    except Exception:  # noqa
                        self._warn(_('Could not clear temporary Job Number on posted invoice %s.', source_name or move.name))
            except Exception as e:
                self._warn(_('Could not post invoice %s: %s. Left as draft.', source_name or move.name, e))
        elif state == 'posted' and 'job_number_id' in move._fields and not move.job_number_id:
            self._warn(_('Invoice %s left draft: no Job Number available to satisfy posting rules.', source_name or move.name))
        elif state == 'cancel':
            move.button_cancel()

        self._link('account.move', m['id'], move)
        self.created += 1
        self._note(_('Invoice created %(n)s (state %(s)s)', n=move.name, s=move.state))
        if abs((m.get('amount_total') or 0) - move.amount_total) > 0.05:
            self._warn(_('Invoice %(n)s total differs: Odoo 19 %(a)s vs Odoo 20 %(b)s',
                         n=move.name, a=m.get('amount_total'), b=move.amount_total))
        return move
    # --------------------------------------------------------------- payments
    def _payment_journal(self, remote_journal_id=None):
        """Bank/cash journal for customer payments. Prefer mapped source journal, else any bank/cash."""
        Journal = self.env['account.journal']
        if remote_journal_id:
            try:
                return self.journal(remote_journal_id)
            except Exception:  # noqa
                pass
        j = Journal.search([
            ('company_id', '=', self.company.id),
            ('type', 'in', ('bank', 'cash')),
        ], limit=1)
        if not j:
            raise UserError(_('No bank/cash journal in Odoo 20 for company %s (needed for payments).',
                              self.company.name))
        return j

    def _create_and_reconcile_payment(self, move, amount, date, partner, journal, currency=None,
                                      payment_type=None, partner_type=None, memo='', remote_pay_id=None):
        Pay = self.env['account.payment']
        if remote_pay_id:
            existing = self._mapped('account.payment', remote_pay_id)
            if existing:
                pay = existing
            else:
                pay = False
        else:
            pay = False
        if not pay:
            ptype = payment_type or ('inbound' if move.move_type in ('out_invoice', 'out_refund') else 'outbound')
            if move.move_type in ('out_refund', 'in_refund'):
                ptype = 'outbound' if move.move_type == 'out_refund' else 'inbound'
            pvals = {
                'payment_type': ptype,
                'partner_type': partner_type or (
                    'customer' if move.move_type in ('out_invoice', 'out_refund') else 'supplier'),
                'partner_id': partner.id,
                'amount': abs(amount),
                'date': date or fields.Date.context_today(self.env.user),
                'company_id': self.company.id,
                'journal_id': journal.id,
            }
            memo_f = self.lf('account.payment', 'memo', 'ref')
            pvals[memo_f] = memo or ('Migration payment for %s' % move.name)
            if currency:
                pvals['currency_id'] = currency.id
            pay = Pay.create(pvals)
            # without an outstanding account there is no journal entry and nothing can be reconciled
            if not pay.outstanding_account_id:
                pay.outstanding_account_id = pay._get_outstanding_account(pay.payment_type)
            pay.action_post()
            if remote_pay_id:
                self._link('account.payment', remote_pay_id, pay)
            self.created += 1
            self._note(_('Payment created %(n)s for %(a)s on %(i)s', n=pay.name, a=amount, i=move.name))
        if not pay.move_id:     # created by an earlier run without a journal entry: post it again with one
            pay.action_draft()
            pay.outstanding_account_id = pay._get_outstanding_account(pay.payment_type)
            pay.action_post()
            self.created += 1
            self._note(_('Journal entry added to payment %s', pay.name))
        recv = (move.line_ids + pay.move_id.line_ids).filtered(
            lambda l: l.account_id.account_type in ('asset_receivable', 'liability_payable')
            and not l.reconciled and l.parent_state == 'posted')
        if len(recv.mapped('move_id')) == 2:
            recv.reconcile()
            self._note(_('Reconciled %(i)s with %(p)s', i=move.name, p=pay.name))
        return pay

    def _payments(self, rmove, move):
        # Odoo 20 may use 'reconciled' instead of 'paid'.
        local_paid = move.payment_state in ('paid', 'in_payment', 'reversed', 'reconciled')
        if move.state != 'posted' or local_paid:
            return
        src_paid = rmove.get('payment_state') in ('paid', 'in_payment', 'partial', 'reconciled')
        if not src_paid:
            return
        rc = self.rc
        pay_ids = set(rids(rmove.get('matched_payment_ids')))
        # Fallback: partial reconciles → payment_id on counter lines
        if not pay_ids:
            try:
                rec_ids = rc.search('account.partial.reconcile', [
                    '|', ('debit_move_id.move_id', '=', rmove['id']),
                    ('credit_move_id.move_id', '=', rmove['id'])])
            except Exception:  # noqa
                rec_ids = []
            if rec_ids:
                recs = rc.read('account.partial.reconcile', rec_ids, ['debit_move_id', 'credit_move_id'])
                line_ids = {rid(r['debit_move_id']) for r in recs} | {rid(r['credit_move_id']) for r in recs}
                counter = [l for l in rc.read('account.move.line', list(line_ids), ['move_id', 'payment_id'])
                           if rid(l.get('move_id')) != rmove['id']]
                pay_ids = {rid(l.get('payment_id')) for l in counter if rid(l.get('payment_id'))}
                if len(pay_ids) < len({rid(l.get('move_id')) for l in counter}):
                    self._warn(_(
                        'Invoice %s is also reconciled with non-payment entries (e.g. credit notes); '
                        'those links were not migrated.', move.name))

        if pay_ids:
            self._cancel_extra_payments(rmove, move)
        for pid in sorted(pay_ids):
            try:
                with self.env.cr.savepoint():
                    p = rc.read_one('account.payment', pid, PAY_READ)
                    if p.get('state') in ('draft', 'canceled', 'cancel', 'rejected'):
                        continue
                    journal = self._payment_journal(rid(p.get('journal_id')))
                    currency = self.currency(rid(p['currency_id'])) if rid(p.get('currency_id')) else move.currency_id
                    partner = self.partner(rid(p.get('partner_id')), create=True) or move.partner_id
                    memo = '%s [%s]' % (p.get('memo') or p.get('ref') or '', p['name'])
                    self._create_and_reconcile_payment(
                        move, p['amount'], p.get('date'), partner, journal, currency,
                        payment_type=p.get('payment_type'), partner_type=p.get('partner_type'),
                        memo=memo, remote_pay_id=pid)
            except Exception as exc:  # noqa
                self._warn(_('Payment %s for invoice %s failed: %s', pid, move.name, exc))

        # Source is paid/partial but residual still open → create one payment for the residual
        move.invalidate_recordset(['amount_residual', 'payment_state'])
        # only when Odoo 19 has no payment record at all, otherwise this would pay the invoice twice
        if not pay_ids and move.amount_residual and abs(move.amount_residual) > 0.05 and \
                rmove.get('payment_state') in ('paid', 'in_payment', 'reconciled'):
            try:
                with self.env.cr.savepoint():
                    journal = self._payment_journal()
                    self._create_and_reconcile_payment(
                        move, move.amount_residual,
                        rmove.get('invoice_date') or move.invoice_date,
                        move.partner_id, journal, move.currency_id,
                        memo='Migration residual for %s' % (rmove.get('name') or move.name))
            except Exception as exc:  # noqa
                self._warn(_('Residual payment for %s failed: %s', move.name, exc))

        move.invalidate_recordset(['amount_residual', 'payment_state'])
        if rmove.get('amount_residual') is not None and \
                abs(abs(rmove['amount_residual']) - abs(move.amount_residual)) > 0.05:
            self._warn(_('Invoice %(n)s open balance differs: Odoo 19 %(a)s vs Odoo 20 %(b)s',
                         n=move.name, a=rmove['amount_residual'], b=move.amount_residual))

    def _cancel_extra_payments(self, rmove, move):
        """Earlier runs added a second 'residual' payment next to the real one. Cancel those."""
        memo_f = self.lf('account.payment', 'memo', 'ref')
        extra = self.env['account.payment'].search([
            ('company_id', '=', self.company.id),
            (memo_f, '=', 'Migration residual for %s' % (rmove.get('name') or move.name)),
            ('state', 'not in', ('canceled', 'cancel'))])
        for pay in extra:
            lines = pay.move_id.line_ids
            if lines.matched_debit_ids or lines.matched_credit_ids:
                continue    # it is settling something: leave it
            try:
                with self.env.cr.savepoint():
                    if pay.state != 'draft':
                        pay.action_draft()
                    pay.action_cancel()
                self.created += 1
                self._note(_('Duplicate payment %s cancelled', pay.name))
            except Exception as exc:  # noqa
                self._warn(_('Could not cancel duplicate payment %(p)s: %(e)s', p=pay.name, e=exc))

    # ======================================================================
    # PURCHASE: order + lines -> receipts / returns -> bills / refunds -> payments -> attachments
    # ======================================================================
    # No e-mails, followers or tracking messages while importing history.
    _PO_CONTEXT = {'tracking_disable': True, 'mail_create_nolog': True, 'mail_create_nosubscribe': True,
                   'mail_auto_subscribe_no_notify': True, 'mail_notrack': True, 'skip_intercompany_sync': True}

    def _po_env(self, model):
        return self.env[model].with_company(self.company).with_context(**self._PO_CONTEXT)

    def _po_step(self, label, fn, *args):
        """Run one step in a savepoint. On failure the step is rolled back and reported, the rest goes on."""
        memo, docs, created = dict(self.memo), list(self._docs), self.created
        try:
            with self.env.cr.savepoint():
                return fn(*args)
        except Exception as exc:  # noqa
            # records created inside the step are gone: do not keep them in the caches
            self.memo, self._docs, self.created = memo, docs, created
            self._warn(_('%(l)s not fully migrated: %(e)s', l=label, e=exc))
            return None

    def _one_purchase(self, remote_id):
        rc = self.rc
        po = rc.read_one('purchase.order', remote_id, PO_READ)
        self.last_name = po.get('name')
        # purchases keep the job number in x_studio_job_code
        po['x_studio_job_number'] = self._job_value(po)
        PO = self._po_env('purchase.order').with_context(active_test=False)
        rlines = sorted(rc.read('purchase.order.line', rids(po.get('order_line')), POL_READ),
                        key=lambda l: (l.get('sequence') or 0, l['id']))
        order = self._mapped('purchase.order', remote_id)
        new_order = False
        if not order:
            dup = PO.search([('name', '=', po['name']), ('company_id', '=', self.company.id)], limit=1)
            if dup:
                if not self._adopt_purchase(po, rlines, dup):
                    self._warn(_('Another purchase order already has the number %s in Odoo 20 (other vendor or total); left untouched, its bills were not checked.', po['name']))
                    return 'warning', dup, '; '.join(self.notes)
                order = dup
            else:
                order = self._create_purchase(po, rlines)
                new_order = True
        if not new_order:
            self._note(_('Purchase order %s already exists: skipped, checking its receipts, bills and payments', order.name))
        order = order.with_company(self.company).with_context(**self._PO_CONTEXT)
        line_map = {l['id']: self._mapped('purchase.order.line', l['id']) for l in rlines}
        if not new_order:
            self._po_step(_('job number of %s', order.name), self._po_fill_job, order, po['x_studio_job_number'])
        if abs((po.get('amount_total') or 0) - order.amount_total) > 0.05:
            self._warn(_('Total differs: Odoo 19 %(a)s vs Odoo 20 %(b)s', a=po.get('amount_total'), b=order.amount_total))

        self._docs = [('purchase.order', po['id'], order)]
        self._po_step(_('receipts'), self._po_receipts, po, order, line_map)
        self._po_step(_('vendor bills'), self._po_bills, po, order, line_map)
        if self.cfg.copy_attachments:
            for rmodel, rec_id, rec in list(self._docs):
                self._po_step(_('attachments of %s', rec.display_name), self._po_attachments, rmodel, rec_id, rec)
                if rmodel == 'account.move':
                    self._po_step(_('bill preview of %s', rec.display_name), self._po_main_attachment, rec_id, rec)
        if new_order or self.created:      # a plain re-run must not undo receipts made later in Odoo 20
            self._po_step(_('purchase statuses'), self._sync_purchase_status, po, order, rlines, line_map)
        if not new_order:
            self._po_step(_('purchase taxes'), self._apply_po_taxes, rlines, line_map)
        status = 'warning' if self.warnings else ('success' if (new_order or self.created) else 'skipped')
        return status, order, '; '.join(self.notes) or _('Already migrated')

    # -------------------------------------------------- purchase order + lines
    def _adopt_purchase(self, po, rlines, order):
        """The order is in Odoo 20 but this configuration does not know it: use it when number, vendor and total are
        the same, so that its bills and payments can be checked. The order itself is not changed."""
        try:
            partner = self.partner(rid(po['partner_id']), create=False)
        except UserError:       # vendor unknown in Odoo 20: this is not the same order
            return False
        if order.partner_id.commercial_partner_id != partner.commercial_partner_id \
                or abs(order.amount_total - (po.get('amount_total') or 0)) > 0.05 \
                or self._is_migrated(order):
            return False
        free = order.order_line.filtered(lambda l: not l.display_type).sorted(lambda l: (l.sequence, l.id))
        for rl in rlines:
            if rl.get('display_type'):
                continue
            try:
                product = self.product(rid(rl.get('product_id')), create=False)
            except UserError:
                continue
            ll = free.filtered(lambda l: l.product_id == product
                               and float_compare(l.product_qty, rl.get('product_qty') or 0.0, precision_digits=4) == 0
                               and float_compare(l.price_unit, rl.get('price_unit') or 0.0, precision_digits=4) == 0)[:1]
            if ll:
                self._link('purchase.order.line', rl['id'], ll)
                free -= ll
        self._link('purchase.order', po['id'], order)
        return True

    def _is_migrated(self, rec):
        """Was this Odoo 20 record created or linked by the current configuration?"""
        return bool(self.Map.search_count([('config_id', '=', self.cfg.id), ('local_model', '=', rec._name),
                                           ('local_id', '=', rec.id)]))

    def _po_tax_mode(self, model, lines, qty_field):
        """Odoo 20 only: tell whether the unit prices include tax, worked out from the Odoo 19 line amounts."""
        if 'document_tax_mode' not in self.env[model]._fields:
            return {}
        for l in lines:
            sub, tot = l.get('price_subtotal') or 0.0, l.get('price_total') or 0.0
            if abs(tot - sub) < 0.02:
                continue
            gross = (l.get(qty_field) or 0.0) * (l.get('price_unit') or 0.0) * (1 - (l.get('discount') or 0.0) / 100)
            return {'document_tax_mode': 'tax_included' if abs(gross - tot) < abs(gross - sub) else 'tax_excluded'}
        return {}

    def _po_picking_type(self, remote_type_id, code=None):
        """Same operation (receipt / dropship / delivery) in the matching warehouse."""
        wh = False
        if remote_type_id:
            d = self._memo(('po_ptype', remote_type_id), lambda: self.rc.read_one(
                'stock.picking.type', remote_type_id, ['code', 'warehouse_id']))
            code, wh = d.get('code') or code, rid(d.get('warehouse_id'))
        return self._picking_type(code or 'incoming', self.warehouse(wh))

    def _po_user(self, remote_id):
        """Buyer; documents made automatically by OdooBot get no buyer (that user cannot be activated)."""
        login = self._memo(('po_login', remote_id), lambda: self.rc.read_one('res.users', remote_id, ['login'])['login'])
        return False if login == '__system__' else self.user(remote_id).id

    def _job_value(self, data):
        value = data.get('x_studio_job_code') or data.get('x_studio_job_number')
        if isinstance(value, (list, tuple)):    # many2one in Odoo 19
            value = value[1]
        return str(value or '').strip()

    def _po_fill_job(self, record, value):
        """Purchase orders / bills migrated earlier without their job number."""
        if 'job_number_id' not in record._fields or record.job_number_id:
            return
        vals = self._po_job(record._name, value)
        if vals:
            record.write(vals)
            self.created += 1
            self._note(_('Job number filled on %s', record.display_name))

    def _po_job(self, model, value):
        """Job number of a purchase order / bill. Creates a missing one itself: job_number() filters the
        analytic plans by company_id, a field account.analytic.plan does not have in Odoo 20."""
        value = str(value or '').strip()
        if not value or 'job_number_id' not in self.env[model]._fields:
            return {}
        Account = self.env['account.analytic.account'].with_context(active_test=False)
        if ('job_number', value) not in self.memo and not Account.search_count(
                [('name', '=', value), ('company_id', '=', self.company.id)]):
            plan = self.env['account.analytic.plan'].search([], limit=1)
            if not plan:
                raise UserError(_('Create an analytic plan in Odoo 20 first (needed for job number %s).', value))
            self.memo[('job_number', value)] = Account.create(
                {'name': value, 'company_id': self.company.id, 'plan_id': plan.id})
            self._note(_('Job Number created: %s', value))
        return {'job_number_id': self.job_number(value).id}

    def _pol_vals(self, l, confirmed):
        L = self.env['purchase.order.line']._fields
        vals = {'sequence': l.get('sequence') or 10, 'name': l.get('name') or '/',
                'display_type': l.get('display_type') or False}
        if vals['display_type']:
            vals['product_qty'] = 0.0
            return vals
        prod = self.product(rid(l.get('product_id')), create=self.cfg.create_missing)
        if prod:
            vals['product_id'] = prod.id
        vals.update(product_qty=l.get('product_qty') or 0.0, price_unit=l.get('price_unit') or 0.0,
                    discount=l.get('discount') or 0.0)
        if l.get('date_planned'):
            vals['date_planned'] = l['date_planned']
            if confirmed and 'date_promised' in L:
                vals['date_promised'] = l['date_planned']
        if 'is_downpayment' in L:
            vals['is_downpayment'] = bool(l.get('is_downpayment'))
        vals[self.lf('purchase.order.line', 'tax_ids', 'taxes_id')] = [
            (6, 0, self.taxes(l.get('tax_ids') or l.get('taxes_id')))]
        # Odoo 19: product_uom_id, Odoo 20: uom_id
        ruom = rid(l.get('uom_id') or l.get('product_uom_id') or l.get('product_uom'))
        if ruom:
            vals[self.lf('purchase.order.line', 'uom_id', 'product_uom_id', 'product_uom')] = self.uom(ruom).id
        return vals

    def _create_purchase(self, po, rlines):
        PO = self._po_env('purchase.order')
        state = po.get('state') or 'draft'
        locked = bool(po.get('locked'))
        if state == 'done':     # databases coming from older versions
            state, locked = 'purchase', True
        confirmed = state == 'purchase'
        partner = self.partner(rid(po['partner_id']), create=self.cfg.create_missing)
        vals = {
            'name': po['name'], 'company_id': self.company.id, 'partner_id': partner.id,
            'date_order': po.get('date_order'), 'origin': po.get('origin') or False,
            'partner_ref': po.get('partner_ref') or False, 'note': po.get('note') or False,
            'priority': po.get('priority') or '0', 'acknowledged': bool(po.get('acknowledged')),
        }
        if rid(po.get('dest_address_id')):
            vals['dest_address_id'] = self.partner(rid(po['dest_address_id']), create=True).id
        if rid(po.get('user_id')):
            vals['user_id'] = self._po_user(rid(po['user_id']))
        if rid(po.get('payment_term_id')):
            vals['payment_term_id'] = self.payment_term(rid(po['payment_term_id'])).id
        if rid(po.get('currency_id')):
            vals['currency_id'] = self.currency(rid(po['currency_id'])).id
        if 'picking_type_id' in PO._fields:
            vals['picking_type_id'] = self._po_picking_type(rid(po.get('picking_type_id'))).id
        vals.update(self._po_tax_mode('purchase.order', rlines, 'product_qty'))
        vals.update(self._po_job('purchase.order', po.get('x_studio_job_number')))
        vals = {k: v for k, v in vals.items() if k in PO._fields}
        vals['order_line'] = [(0, 0, self._pol_vals(l, confirmed)) for l in rlines]
        order = PO.create(vals)

        for rl, ll in zip(rlines, order.order_line.sorted('id')):
            self._link('purchase.order.line', rl['id'], ll)
            if not rl.get('display_type'):
                self._fix_po_line(rl, ll)
        self._link('purchase.order', po['id'], order)

        # Original state WITHOUT button_confirm(): no automatic receipt, no e-mail to the vendor.
        write = {'state': state, 'date_approve': po.get('date_approve') or False}
        if 'locked' in order._fields:
            write['locked'] = locked
        order.sudo().write(write)
        self.created += 1
        self._note(_('Purchase order created %(n)s (state %(s)s)', n=order.name, s=order.state))
        return order

    def _fix_po_line(self, rl, ll):
        """Odoo may replace price / discount / taxes from the vendor pricelist: put the Odoo 19 values back."""
        fix = {}
        for f in ('product_qty', 'price_unit', 'discount'):
            if float_compare(ll[f], rl.get(f) or 0.0, precision_digits=6) != 0:
                fix[f] = rl.get(f) or 0.0
        tax_f = self.lf('purchase.order.line', 'tax_ids', 'taxes_id')
        want = self.taxes(rl.get('tax_ids') or rl.get('taxes_id'))
        if set(want) != set(ll[tax_f].ids):
            fix[tax_f] = [(6, 0, want)]
        if fix:
            ll.write(fix)

    # ------------------------------------------------------ receipts / returns
    def _po_location(self, remote_id, fallback):
        """Vendor / customer locations by usage, internal ones by full name, otherwise the operation default."""
        if not remote_id:
            return fallback

        def f():
            d = self.rc.read_one('stock.location', remote_id, ['usage', 'complete_name'])
            Loc = self.env['stock.location']
            dom = [('company_id', 'in', [False, self.company.id]), ('usage', '=', d.get('usage'))]
            loc = Loc.search(dom + [('complete_name', '=', d.get('complete_name'))], limit=1)
            if not loc and d.get('usage') in ('supplier', 'customer'):
                loc = Loc.search(dom, limit=1)
            return loc
        return self._memo(('po_location', remote_id), f) or fallback

    def _po_reference(self, order):
        """Odoo 20 groups the documents of one order with stock.reference."""
        if 'reference_ids' not in order._fields or 'reference_ids' not in self.env['stock.move']._fields:
            return {}
        if not order.reference_ids:
            order.reference_ids = [(0, 0, {'name': order.name})]
        return {'reference_ids': [(6, 0, order.reference_ids.ids)]}

    def _po_link_moves(self, rmoves, line_map):
        """A receipt shared by several orders: attach its moves to the lines of the current order."""
        for rm in rmoves:
            lm = self._mapped('stock.move', rm['id'])
            ll = line_map.get(rid(rm.get('purchase_line_id')))
            if lm and ll and not lm.purchase_line_id:
                lm.with_context(**self._PO_CONTEXT).write({'purchase_line_id': ll.id})
                self.created += 1

    def _po_receipts(self, po, order, line_map):
        rc = self.rc
        if 'purchase_line_id' not in self.env['stock.move']._fields:
            raise UserError(_('Install purchase_stock in Odoo 20 to migrate receipts.'))
        # picking_ids also holds backorders and returns, which do not have the order number as origin
        ids = rids(po.get('picking_ids')) or rc.search(
            'stock.picking', [('origin', '=', po['name']), ('company_id', '=', self.rcid)])
        if not ids:
            return
        reference = self._po_reference(order)
        for p in sorted(rc.read('stock.picking', ids, PO_PICK_READ), key=lambda x: x['id']):
            rmoves = sorted(rc.read('stock.move', rids(p.get('move_ids') or p.get('move_ids_without_package')),
                                    PO_MOVE_READ), key=lambda x: x['id'])
            picking = self._mapped('stock.picking', p['id'])
            if picking:
                self._po_link_moves(rmoves, line_map)
            elif any(not self._is_migrated(x) for x in order.picking_ids):
                self._note(_('Receipt %s not created: the order already has its own receipts in Odoo 20', p['name']))
                continue
            else:
                picking = self._create_receipt(p, rmoves, order, line_map, reference)
            self._docs.append(('stock.picking', p['id'], picking))

    def _create_receipt(self, p, rmoves, order, line_map, reference):
        Picking, Move = self._po_env('stock.picking'), self.env['stock.move']
        ptype = self._po_picking_type(rid(p.get('picking_type_id')), p.get('picking_type_code'))
        src = self._po_location(rid(p.get('location_id')), ptype.default_location_src_id)
        dest = self._po_location(rid(p.get('location_dest_id')), ptype.default_location_dest_id)
        uom_f = self.lf('stock.move', 'uom_id', 'product_uom', 'product_uom_id')   # Odoo 20: uom_id
        mvals = []
        for m in rmoves:
            prod = self.product(rid(m.get('product_id')), create=True)
            ruom = rid(m.get('uom_id') or m.get('product_uom'))
            ll = line_map.get(rid(m.get('purchase_line_id')))
            origin_move = self._mapped('stock.move', rid(m['origin_returned_move_id'])) \
                if rid(m.get('origin_returned_move_id')) else None
            mv = {'name': m.get('description_picking') or m.get('name') or prod.display_name,
                  'description_picking': m.get('description_picking') or False,
                  'product_id': prod.id, 'product_uom_qty': m.get('product_uom_qty') or 0.0,
                  uom_f: self.uom(ruom).id if ruom else prod.uom_id.id,
                  'location_id': src.id, 'location_dest_id': dest.id, 'company_id': self.company.id,
                  'origin': order.name, 'to_refund': bool(m.get('to_refund')),
                  'purchase_line_id': ll.id if ll else False,
                  'origin_returned_move_id': origin_move.id if origin_move else False}
            if m.get('date'):
                mv['date'] = m['date']
            mv.update(reference)
            mvals.append((0, 0, {k: v for k, v in mv.items() if k in Move._fields}))

        name = p['name']
        if Picking.with_context(active_test=False).search_count(
                [('name', '=', name), ('company_id', '=', self.company.id)]):
            # Transfer numbers are unique per company, and this one belongs to another Odoo 20 transfer.
            name = '%s-V19-%s' % (name, p['id'])
            self._note(_('Transfer number %(a)s is already used in Odoo 20, imported as %(b)s', a=p['name'], b=name))
        partner = self.partner(rid(p.get('partner_id')), create=True) or order.partner_id
        vals = {'name': name, 'picking_type_id': ptype.id, 'origin': p.get('origin') or order.name,
                'partner_id': partner.id, 'location_id': src.id, 'location_dest_id': dest.id,
                'scheduled_date': p.get('scheduled_date'), 'company_id': self.company.id, 'move_ids': mvals}
        for f in ('return_id', 'backorder_id'):
            linked = self._mapped('stock.picking', rid(p[f])) if rid(p.get(f)) else None
            if linked:
                vals[f] = linked.id
        picking = Picking.create({k: v for k, v in vals.items() if k in Picking._fields})
        moves = picking.move_ids.sorted('id')
        for rm, lm in zip(rmoves, moves):
            self._link('stock.move', rm['id'], lm)

        state = p.get('state') or 'draft'
        if state in ('done', 'cancel'):
            # Historical document: states are set directly, NO stock move lines / quants / valuation are created.
            for rm, lm in zip(rmoves, moves):
                done = rm.get('state') == 'done'
                self._sql('UPDATE stock_move SET state=%s, quantity=%s, picked=%s, date=COALESCE(%s, date) WHERE id=%s',
                          (rm.get('state') or state, (rm.get('quantity') or 0.0) if done else 0.0, done,
                           rm.get('date') or None, lm.id))
            self._sql('UPDATE stock_picking SET state=%s, date_done=%s, date_deadline=%s WHERE id=%s',
                      (state, p.get('date_done') or None, p.get('date_deadline') or None, picking.id))
            self._note(_('Receipt created %(n)s (state %(s)s, no stock impact)', n=picking.name, s=state))
        elif state == 'draft':
            self._note(_('Receipt created %(n)s (state draft)', n=picking.name))
        else:
            # Still open in Odoo 19: confirm it for real so that it can be received in Odoo 20.
            moves._action_confirm(merge=False)
            moves._action_assign()
            self._note(_('Open receipt created %(n)s (state %(s)s, to be validated in Odoo 20)',
                         n=picking.name, s=picking.state))
        self._link('stock.picking', p['id'], picking)
        self.created += 1
        return picking

    # --------------------------------------------------- vendor bills / refunds
    def _po_bills(self, po, order, line_map):
        rc = self.rc
        ids = rids(po.get('invoice_ids'))
        if not ids:
            self._note(_('No vendor bill in Odoo 19'))
            return
        bills = []
        for m in sorted(rc.read('account.move', ids, BILL_READ + self._extra_names('invoice')), key=lambda x: x['id']):
            if m.get('move_type') not in ('in_invoice', 'in_refund'):
                continue
            rlines = sorted(rc.read('account.move.line', rids(m.get('invoice_line_ids')), BILL_LINE_READ),
                            key=lambda l: (l.get('sequence') or 0, l['id']))
            # the bill's own job code, else the one of its purchase order
            m['x_studio_job_number'] = self._job_value(m) or po.get('x_studio_job_number')
            move = self._mapped('account.move', m['id'])
            if move:
                self._po_step(_('job number of %s', move.name or m['id']), self._po_fill_job, move,
                              m['x_studio_job_number'])
                self._po_link_bill_lines(rlines, line_map)
                self._po_step(_('accounts of bill %s', move.name or m['id']), self._fix_bill_accounts, rlines, move)
                self._po_step(_('taxes of bill %s', move.name or m['id']), self._apply_move_taxes, rlines, move)
                self._retry_bill(m, move, order)
            else:
                move = self._po_step(_('Bill %s', m.get('name') or m.get('ref') or m['id']),
                                     self._create_bill, m, rlines, line_map, order)
            if move:
                bills.append((m, move))
                self._docs.append(('account.move', m['id'], move))
        # Payments only once every bill AND refund exists: they can be reconciled with each other.
        for m, move in bills:
            self._po_step(_('Payments of %s', move.name or m.get('name')), self._bill_payments, m, move)
            self._note(_('CHECK bill %(n)s: Odoo 19 %(a)s / %(b)s, Odoo 20 %(c)s / %(d)s', n=m.get('name') or m.get('ref') or m['id'],
                         a=m.get('state'), b=m.get('payment_state'), c=move.state, d=move.payment_state))

    def _po_account(self, remote_id):
        """Odoo 20 account by code, otherwise by exact name and type when exactly one matches: some charts
        (India) no longer have codes in Odoo 20, so 210700 Purchase Expense is just "Purchase Expense"."""
        def f():
            d = self.rc.read_one('account.account', remote_id, ['code', 'name', 'account_type'])
            Account = self.env['account.account'].with_company(self.company)
            dom = [('company_ids', 'parent_of', self.company.id)]
            acc = Account.search(dom + [('code', '=', d['code'])], limit=1) if d.get('code') else Account
            if not acc:
                same = Account.search(dom + [('name', '=ilike', self._esc_like(d['name'])),
                                             ('account_type', '=', d['account_type'])], limit=2)
                if not same:     # the account type may differ between the two charts
                    same = Account.search(dom + [('name', '=ilike', self._esc_like(d['name']))], limit=2)
                if len(same) == 1:
                    acc = same
                    self._note(_('Account %(a)s matched by name: %(b)s',
                                 a='%s %s' % (d.get('code') or '', d['name']), b=acc.display_name))
            return acc
        return self._memo(('po_account', remote_id), f)

    def _fix_bill_accounts(self, rlines, move):
        """Re-run: put the right account on lines that got the default one because the account was missing.
        A line whose account was changed by hand to something else is left alone."""
        for rl in rlines:
            aml = self._mapped('account.move.line', rl['id'])
            if not aml or not rid(rl.get('account_id')) or aml.display_type != 'product':
                continue
            acc = self._po_account(rid(rl['account_id']))
            aml = aml.with_company(self.company).with_context(**self._PO_CONTEXT)
            if not acc or aml.account_id == acc:
                continue
            default = move.journal_id.default_account_id
            if aml.product_id:
                accounts = aml.product_id.product_tmpl_id.with_company(self.company).get_product_accounts(
                    fiscal_pos=move.fiscal_position_id)
                for key in ('expense', 'stock_valuation'):
                    default |= accounts.get(key) or default.browse()
            if aml.account_id not in default:
                continue
            old = aml.account_id.display_name
            aml.write({'account_id': acc.id})
            self.created += 1
            self._note(_('Bill %(n)s: account changed from %(a)s to %(b)s', n=move.name or move.id, a=old, b=acc.display_name))

    def _po_link_bill_lines(self, rlines, line_map):
        """A bill covering several orders: attach its lines to the order being migrated now."""
        for rl in rlines:
            ll = line_map.get(rid(rl.get('purchase_line_id')))
            aml = self._mapped('account.move.line', rl['id'])
            if ll and aml and not aml.purchase_line_id:
                aml.with_context(**self._PO_CONTEXT).write({'purchase_line_id': ll.id})
                self.created += 1

    def _post_bill(self, move, source_name, order=None):
        def post():
            with self.env.cr.savepoint():
                move.action_post()
        try:
            try:
                post()
            except Exception:  # noqa
                # Odoo 20 may ask for a job number that is only on the purchase order: use that one and try again.
                if 'job_number_id' not in move._fields or move.job_number_id:
                    raise
                job = order.job_number_id if order and 'job_number_id' in order._fields else False
                temporary = not job
                if temporary:       # no job number in Odoo 19: needed only to get past the posting check
                    job = self._temp_job_number()
                with self.env.cr.savepoint():
                    move.write({'job_number_id': job.id})
                    post()
                if temporary:
                    try:
                        with self.env.cr.savepoint():
                            move.write({'job_number_id': False})
                        self._note(_('Bill %s had no job number: posted with a temporary one, then cleared',
                                     source_name or move.name))
                    except Exception:  # noqa
                        self._warn(_('Could not clear the temporary Job Number on bill %s.', source_name or move.name))
                else:
                    self._note(_('Bill %(n)s had no job number, taken from the purchase order: %(j)s',
                                 n=source_name or move.name, j=job.display_name))
        except Exception as exc:  # noqa
            self._warn(_('Could not post bill %(n)s: %(e)s. Left as draft.', n=source_name or move.id, e=exc))
            return False
        if source_name and move.name != source_name:
            self._warn(_('Bill %(a)s was numbered %(b)s by Odoo 20.', a=source_name, b=move.name))
        return move.state == 'posted'

    def _retry_bill(self, m, move, order):
        """Posting failed in an earlier run: try again now that the cause may be fixed. Bills that a user reset to
        draft, and possible duplicates of a bill entered by hand, stay in draft."""
        if m.get('state') != 'posted' or move.state != 'draft' or move.posted_before:
            return
        same = self._po_env('account.move').search([
            ('name', '=', m.get('name')), ('id', '!=', move.id), ('company_id', '=', self.company.id),
            ('move_type', 'in', ('in_invoice', 'in_refund')),
            ('commercial_partner_id', '=', move.commercial_partner_id.id)])
        if any(not self._is_migrated(b) for b in same):
            self._warn(_('Bill %s already exists for this vendor in Odoo 20. Left as draft, please check for a duplicate.', m.get('name')))
            return
        move = move.with_company(self.company).with_context(**self._PO_CONTEXT)
        if self._post_bill(move, move.name if move.name not in (False, '/') else False, order):
            self.created += 1
            self._note(_('Bill %s posted', move.name))

    def _bill_entered_by_hand(self, m, partner, order):
        """The same bill typed in Odoo 20 under another number: on this order, or with the same vendor reference."""
        def found(bills):
            return bills.filtered(lambda b: b.move_type == m['move_type'] and b.state != 'cancel'
                                  and b.commercial_partner_id == partner.commercial_partner_id
                                  and b.currency_id.name == self.currency(rid(m['currency_id'])).name
                                  and abs(b.amount_total - (m.get('amount_total') or 0)) <= 0.05
                                  and not self._is_migrated(b))[:1]
        if m.get('state') == 'cancel':
            return self.env['account.move']
        hit = found(order.invoice_ids)
        if not hit and m.get('ref'):
            hit = found(self._po_env('account.move').search([
                ('ref', '=', m['ref']), ('company_id', '=', self.company.id), ('move_type', '=', m['move_type'])]))
        return hit

    def _create_bill(self, m, rlines, line_map, order):
        Move = self._po_env('account.move')
        partner = self.partner(rid(m.get('partner_id')), create=True)
        state, source_name = m.get('state'), m.get('name') if m.get('name') not in (False, None, '', '/') else False
        keep_draft = False
        if source_name:
            same = Move.search([('name', '=', source_name), ('company_id', '=', self.company.id),
                                ('move_type', 'in', ('in_invoice', 'in_refund'))], limit=1)
            migrated = same and self.Map.search_count([
                ('config_id', '=', self.cfg.id), ('local_model', '=', 'account.move'), ('local_id', '=', same.id)])
            if same and not migrated and same.commercial_partner_id == partner.commercial_partner_id:
                if same.move_type == m['move_type'] and abs(same.amount_total - (m.get('amount_total') or 0)) <= 0.05:
                    self._link('account.move', m['id'], same)
                    self._note(_('Bill %s already exists, linked', source_name))
                    self._retry_bill(m, same, order)
                    return same
                keep_draft = True
                self._warn(_('Bill %s already exists for this vendor with another total. Left as draft, please check for a duplicate.', source_name))
            elif same:
                self._warn(_('Bill number %s is already used by another bill in Odoo 20; this bill gets a new number.', source_name))
            if same:
                source_name = False

        by_hand = not keep_draft and self._bill_entered_by_hand(m, partner, order)
        if by_hand:
            self._link('account.move', m['id'], by_hand)
            self._note(_('Bill %(a)s was already entered in Odoo 20 as %(b)s, linked', a=m.get('name'), b=by_hand.display_name))
            self._retry_bill(m, by_hand, order)
            return by_hand

        lvals = []
        for l in rlines:
            lv = {'sequence': l.get('sequence') or 10, 'name': l.get('name') or '/',
                  'display_type': l.get('display_type') or 'product'}
            if lv['display_type'] == 'product':
                prod = self.product(rid(l.get('product_id')), create=True)
                if prod:
                    lv['product_id'] = prod.id
                lv.update(quantity=l.get('quantity') or 0.0, price_unit=l.get('price_unit') or 0.0,
                          discount=l.get('discount') or 0.0)
                lv['tax_ids'] = [(6, 0, self.taxes(l.get('tax_ids')))]
                if rid(l.get('product_uom_id')):
                    lv['product_uom_id'] = self.uom(rid(l['product_uom_id'])).id
                if rid(l.get('account_id')):
                    acc = self._po_account(rid(l['account_id']))
                    if acc:
                        lv['account_id'] = acc.id
                    else:
                        self._warn(_('Account "%s" not found in Odoo 20; the default account is used on the bill.',
                                     l['account_id'][1] if isinstance(l['account_id'], (list, tuple)) else l['account_id']))
                ll = line_map.get(rid(l.get('purchase_line_id')))
                if ll:
                    lv['purchase_line_id'] = ll.id
            lvals.append((0, 0, lv))

        vals = {
            'move_type': m['move_type'], 'partner_id': partner.id, 'company_id': self.company.id,
            'invoice_date': m.get('invoice_date') or False,
            'date': m.get('date') or m.get('invoice_date') or False,
            'ref': m.get('ref') or False, 'payment_reference': m.get('payment_reference') or False,
            'invoice_origin': m.get('invoice_origin') or False, 'narration': m.get('narration') or False,
            'journal_id': self.journal(rid(m['journal_id'])).id,
            'invoice_line_ids': lvals,
        }
        currency = self.currency(rid(m['currency_id'])) if rid(m.get('currency_id')) else self.company.currency_id
        vals['currency_id'] = currency.id
        if currency != self.company.currency_id and m.get('invoice_currency_rate') and rid(m.get('company_currency_id')) \
                and self.currency(rid(m['company_currency_id'])) == self.company.currency_id:
            vals['invoice_currency_rate'] = m['invoice_currency_rate']     # same ledger amounts as Odoo 19
        if rid(m.get('invoice_payment_term_id')):
            vals['invoice_payment_term_id'] = self.payment_term(rid(m['invoice_payment_term_id'])).id
        else:
            vals['invoice_date_due'] = m.get('invoice_date_due') or False
        if rid(m.get('invoice_user_id')):
            vals['invoice_user_id'] = self._po_user(rid(m['invoice_user_id']))
        vals.update(self._po_tax_mode('account.move', rlines, 'quantity'))
        vals.update(self._extra_vals('account.move', m, self.cfg.extra_invoice_fields))
        # The job number is copied when there is one; a bill without it is still posted.
        vals.update(self._po_job('account.move', m.get('x_studio_job_number')))
        try:
            with self.env.cr.savepoint():
                move = Move.create(vals)
        except ValidationError as exc:
            raise UserError('%s%s' % (exc, self._tax_country_hint(lvals, 'tax_ids')))

        for rl, ll in zip(rlines, move.invoice_line_ids.sorted('id')):
            self._link('account.move.line', rl['id'], ll)
        self._link('account.move', m['id'], move)
        if source_name:
            move.write({'name': source_name})

        if state == 'posted' and not keep_draft:
            self._post_bill(move, source_name, order)
        elif state == 'cancel':
            move.button_cancel()

        self.created += 1
        self._note(_('Bill created %(n)s (state %(s)s)', n=move.name or source_name or m.get('ref') or move.id, s=move.state))
        if abs((m.get('amount_total') or 0) - move.amount_total) > 0.05:
            self._warn(_('Bill %(n)s total differs: Odoo 19 %(a)s vs Odoo 20 %(b)s',
                         n=move.name, a=m.get('amount_total'), b=move.amount_total))
        return move

    # ------------------------------------------------------------ bill payments
    def _bill_payments(self, m, move):
        """Recreate the payments of a bill / refund, reconcile them, and check the open balance."""
        if m.get('state') != 'posted' or m.get('payment_state') in (False, None, 'not_paid'):
            return
        if move.state != 'posted':
            self._warn(_('Bill %s is not posted in Odoo 20: its payments were not migrated.', m.get('name')))
            return
        rc = self.rc
        pay_ids, refund_ids, others = set(rids(m.get('matched_payment_ids'))), set(), 0
        rec_ids = rc.search('account.partial.reconcile', [
            '|', ('debit_move_id.move_id', '=', m['id']), ('credit_move_id.move_id', '=', m['id'])])
        if rec_ids:
            recs = rc.read('account.partial.reconcile', rec_ids, ['debit_move_id', 'credit_move_id'])
            line_ids = {rid(r['debit_move_id']) for r in recs} | {rid(r['credit_move_id']) for r in recs}
            for l in rc.read('account.move.line', list(line_ids), ['move_id', 'payment_id']):
                counterpart = rid(l.get('move_id'))
                if counterpart == m['id']:
                    continue
                if rid(l.get('payment_id')):
                    pay_ids.add(rid(l['payment_id']))
                elif self._mapped('account.move', counterpart):
                    refund_ids.add(counterpart)
                else:
                    others += 1

        # Paid by hand in Odoo 20 since the last run: creating the Odoo 19 payment too would pay the bill twice.
        paid_by_hand = move.currency_id.is_zero(move.amount_residual) or any(
            not self.Map.search_count([('config_id', '=', self.cfg.id), ('local_model', '=', 'account.payment'),
                                       ('local_id', '=', pay.id)])
            for pay in (move.reconciled_payment_ids if 'reconciled_payment_ids' in move._fields
                        else move.matched_payment_ids))
        for refund_id in sorted(refund_ids):
            self._po_reconcile(move, self._mapped('account.move', refund_id))
        pays = self.env['account.payment']
        for pid in sorted(pay_ids):
            if paid_by_hand and not self._mapped('account.payment', pid):
                self._warn(_('Bill %s already has a payment made in Odoo 20: the Odoo 19 payment was not created.', move.name))
                continue
            pay = self._bill_payment(pid, m, move)
            if not pay:
                continue
            pays |= pay
            self._docs.append(('account.payment', pid, pay))
            if pay.move_id:
                self._po_reconcile(move, pay.move_id)
            elif pay not in move.matched_payment_ids:
                move.write({'matched_payment_ids': [(4, pay.id)]})      # payment without journal entry

        if others:
            self._warn(_('Bill %(n)s: %(c)s settlement(s) made directly from a bank statement or journal entry were not migrated.',
                         n=move.name, c=others))
        if m.get('amount_residual') is not None and abs(abs(m['amount_residual']) - abs(move.amount_residual)) > 0.05:
            self._warn(_('Bill %(n)s open balance differs: Odoo 19 %(a)s vs Odoo 20 %(b)s',
                         n=move.name, a=m['amount_residual'], b=move.amount_residual))
        elif m.get('payment_state') == 'paid' and move.payment_state == 'in_payment' \
                and move.currency_id.is_zero(move.amount_residual):
            # Fully settled. Odoo 20 says "In Payment" only because the bank statement that matched the payment
            # stays in Odoo 19: flag the payment as matched, the bill then becomes Paid like in Odoo 19.
            for pay in pays:
                self._sql("UPDATE account_payment SET is_matched=true, state='reconciled' WHERE id=%s", (pay.id,))
            for f in ('payment_state', 'status_in_payment'):
                if f in move._fields and move._fields[f].store:
                    self.env.add_to_compute(move._fields[f], move)
            self.env.flush_all()
        self._note(_('Bill %(n)s payment status: %(s)s', n=move.name, s=move.payment_state))

    def _bill_payment(self, pid, m, move):
        pay = self._mapped('account.payment', pid)
        if pay:
            return pay
        p = self.rc.read_one('account.payment', pid, BILL_PAY_READ)
        if p.get('state') in ('draft', 'canceled', 'cancel', 'rejected'):
            return None
        Pay = self._po_env('account.payment')
        vals = {
            'payment_type': p['payment_type'], 'partner_type': p['partner_type'],
            'partner_id': (self.partner(rid(p.get('partner_id')), create=True) or move.partner_id).id,
            'amount': p['amount'], 'date': p['date'], 'company_id': self.company.id,
            'journal_id': self.journal(rid(p['journal_id'])).id,
            self.lf('account.payment', 'memo', 'ref'): '%s [%s]' % (p.get('memo') or p.get('ref') or '', p['name']),
        }
        if p.get('payment_reference') and 'payment_reference' in Pay._fields:
            vals['payment_reference'] = p['payment_reference']
        if rid(p.get('currency_id')):
            vals['currency_id'] = self.currency(rid(p['currency_id'])).id
        pay = Pay.create(vals)
        # Without an outstanding account Odoo makes no journal entry, and the bill could never be closed.
        if (rid(p.get('move_id')) or m.get('payment_state') == 'paid') and not pay.outstanding_account_id:
            pay.outstanding_account_id = pay._get_outstanding_account(pay.payment_type)
        pay.action_post()
        self._link('account.payment', pid, pay)
        self.created += 1
        self._note(_('Payment created %(n)s for %(a)s', n=pay.name, a=p['amount']))
        return pay

    def _po_reconcile(self, move, other):
        lines = (move.line_ids + other.line_ids).filtered(
            lambda l: l.account_id.account_type in ('asset_receivable', 'liability_payable')
            and not l.reconciled and l.parent_state == 'posted')
        if len(lines.move_id) != 2:
            return      # already settled
        if len(lines.account_id) > 1:
            self._warn(_('%(a)s and %(b)s use different payable accounts and could not be reconciled.',
                         a=move.name, b=other.name))
            return
        lines.reconcile()
        self._note(_('Reconciled %(i)s with %(p)s', i=move.name, p=other.name))

    # --------------------------------------------- attachments and final status
    def _po_attachments(self, rmodel, remote_id, rec):
        """Same as _copy_attachments(), but Odoo 20 has no ir.attachment.datas any more: the file goes in 'raw'."""
        rc, Att = self.rc, self.env['ir.attachment']
        dom = [('res_model', '=', rmodel), ('res_id', '=', remote_id), ('type', '=', 'binary'),
               ('res_field', '=', False)]
        limit, copied = (self.cfg.attachment_max_mb or 10) * 1024 * 1024, 0
        for a in rc.read('ir.attachment', rc.search('ir.attachment', dom),
                         ['name', 'mimetype', 'file_size', 'description']):
            if self._file_done(a['id'], rec):
                continue
            if (a.get('file_size') or 0) > limit:
                self._warn(_('File %(f)s skipped: larger than %(m)s MB', f=a['name'], m=limit // (1024 * 1024)))
                continue
            there = self._free_file(Att.search([
                ('res_model', '=', rec._name), ('res_id', '=', rec.id), ('res_field', '=', False),
                ('name', '=', a['name']), ('file_size', '=', a.get('file_size') or 0)]), a['id'])
            if there:
                self._link('ir.attachment', a['id'], there)
                continue
            datas = rc.read_one('ir.attachment', a['id'], ['datas']).get('datas') or ''
            if not datas and a.get('file_size'):
                self._warn(_('File %s cannot be read from Odoo 19, not copied', a['name']))
                continue
            vals = {'name': a['name'], 'mimetype': a.get('mimetype') or False, 'type': 'binary',
                    'description': a.get('description') or False, 'res_model': rec._name, 'res_id': rec.id}
            vals.update({'datas': datas} if 'datas' in Att._fields else {'raw': base64.b64decode(datas)})
            self._link('ir.attachment', a['id'], Att.create(vals))
            copied += 1
        if copied:
            self.created += 1
            self._note(_('%(n)s file(s) attached to %(r)s', n=copied, r=rec.display_name))

    def _po_main_attachment(self, remote_id, move):
        """Show the same PDF next to the bill as in Odoo 19."""
        if 'message_main_attachment_id' not in move._fields or move.message_main_attachment_id:
            return
        main = rid(self.rc.read_one('account.move', remote_id, ['message_main_attachment_id'])
                   .get('message_main_attachment_id'))
        att = self._mapped('ir.attachment', main) if main else None
        if att:
            move.with_context(**self._PO_CONTEXT).write({'message_main_attachment_id': att.id})

    def _sync_purchase_status(self, po, order, rlines, line_map):
        """Received quantities, receipt status and billing status exactly as in Odoo 19."""
        lines = self.env['purchase.order.line']
        for l in rlines:
            ll = line_map.get(l['id'])
            if not ll or l.get('display_type') or l.get('qty_received') is None:
                continue
            lines |= ll
            manual = l['qty_received'] if ll.qty_received_method == 'manual' else 0.0
            self._sql('UPDATE purchase_order_line SET qty_received=%s, qty_received_manual=%s WHERE id=%s',
                      (l['qty_received'], manual, ll.id))
        if lines:
            lines.modified(['qty_received'])       # billed / to-bill quantities follow from it
            self.env.flush_all()
        for f in ('invoice_status', 'receipt_status', 'effective_date'):
            if f in po and f in order._fields and order._fields[f].store:
                # f is one of the three constants above, never user input
                self._sql('UPDATE purchase_order SET ' + f + '=%s WHERE id=%s', (po[f] or None, order.id))


# """Migration engine: moves one Odoo 19 record (and what hangs on it) into Odoo 20.

# Everything is idempotent: every created/matched record is stored in
# migration.map, so re-running a job never duplicates anything.
# """
# import base64
# import logging
# from dateutil.relativedelta import relativedelta
# from odoo import _
# from odoo.exceptions import UserError
# from odoo.tools import float_compare

# from .client import RemoteClient, rid, rids

# _logger = logging.getLogger(__name__)

# PARTNER_PLAIN = ['name', 'is_company', 'type', 'street', 'street2', 'city', 'zip', 'phone', 'mobile',
#                  'email', 'website', 'vat', 'ref', 'function', 'comment', 'active', 'barcode',
#                  'company_registry', 'customer_rank', 'supplier_rank']
# PARTNER_READ = PARTNER_PLAIN + ['display_name', 'parent_id', 'state_id', 'country_id', 'lang', 'user_id', 'category_id',
#                                 'property_payment_term_id', 'company_id']
# PRODUCT_PLAIN = ['default_code', 'barcode', 'list_price', 'standard_price', 'type', 'is_storable',
#                  'sale_ok', 'purchase_ok', 'description_sale', 'weight', 'volume', 'can_be_expensed',
#                  'hr_expense_ok', 'expense_policy']
# PRODUCT_READ = PRODUCT_PLAIN + ['name', 'display_name', 'active', 'categ_id', 'uom_id', 'uom_po_id', 'taxes_id',
#                                 'tax_ids', 'supplier_taxes_id', 'company_id']
# EMPLOYEE_PLAIN = ['name', 'work_email', 'work_phone', 'mobile_phone', 'barcode', 'job_title', 'active']
# EMPLOYEE_READ = EMPLOYEE_PLAIN + ['display_name', 'company_id', 'department_id', 'job_id', 'parent_id',
#                                   'user_id', 'category_ids']
# EXPENSE_READ = ['name', 'date', 'employee_id', 'product_id', 'quantity', 'unit_amount', 'price_unit',
#                 'total_amount', 'total_amount_currency', 'amount_total', 'currency_id', 'payment_mode',
#                 'description', 'reference', 'vendor_id', 'tax_ids', 'company_id', 'state',
#                 'approval_state', 'approval_date', 'account_id', 'sheet_id']
# SO_READ = ['name', 'state', 'date_order', 'validity_date', 'partner_id', 'partner_invoice_id',
#            'partner_shipping_id', 'user_id', 'payment_term_id', 'pricelist_id', 'warehouse_id',
#            'client_order_ref', 'origin', 'note', 'currency_id', 'order_line', 'invoice_ids',
#            'invoice_status', 'locked', 'commitment_date', 'amount_total']
# SOL_READ = ['sequence', 'display_type', 'name', 'product_id', 'product_uom_qty', 'price_unit', 'discount',
#             'qty_delivered', 'tax_id', 'tax_ids', 'product_uom', 'product_uom_id']
# PICK_READ = ['name', 'state', 'partner_id', 'scheduled_date', 'date_done', 'date_deadline', 'origin',
#              'picking_type_code', 'move_ids', 'move_ids_without_package']
# MOVE_READ = ['name', 'description_picking', 'product_id', 'product_uom_qty', 'quantity', 'product_uom',
#              'state', 'sale_line_id', 'date']
# INV_READ = ['name', 'move_type', 'state', 'partner_id', 'invoice_date', 'invoice_date_due', 'date', 'ref',
#             'payment_reference', 'invoice_origin', 'invoice_payment_term_id', 'journal_id', 'currency_id',
#             'invoice_user_id', 'narration', 'invoice_line_ids', 'payment_state', 'amount_total', 'x_studio_job_number']
# AML_READ = ['sequence', 'display_type', 'name', 'product_id', 'quantity', 'price_unit', 'discount',
#             'tax_ids', 'product_uom_id', 'account_id', 'sale_line_ids']
# PAY_READ = ['name', 'amount', 'date', 'payment_type', 'partner_type', 'partner_id', 'journal_id',
#             'currency_id', 'memo', 'ref', 'state']
# # ---- purchase (each list holds the Odoo 19 AND Odoo 20 names; unknown ones are skipped by the client)
# PO_READ = ['name', 'state', 'locked', 'priority', 'origin', 'partner_ref', 'date_order', 'date_approve',
#            'date_planned', 'partner_id', 'dest_address_id', 'currency_id', 'payment_term_id', 'user_id', 'note',
#            'picking_type_id', 'order_line', 'invoice_ids', 'picking_ids', 'invoice_status', 'receipt_status',
#            'effective_date', 'acknowledged', 'amount_total', 'x_studio_job_number']
# POL_READ = ['sequence', 'display_type', 'name', 'product_id', 'product_qty', 'product_uom', 'product_uom_id',
#             'uom_id', 'price_unit', 'discount', 'taxes_id', 'tax_ids', 'date_planned', 'qty_received',
#             'is_downpayment', 'price_subtotal', 'price_total']
# PO_PICK_READ = PICK_READ + ['picking_type_id', 'location_id', 'location_dest_id', 'return_id', 'backorder_id']
# PO_MOVE_READ = MOVE_READ + ['uom_id', 'purchase_line_id', 'origin_returned_move_id', 'to_refund']
# BILL_READ = INV_READ + ['amount_residual', 'invoice_currency_rate', 'company_currency_id', 'matched_payment_ids',
#                         'message_main_attachment_id']
# BILL_LINE_READ = AML_READ + ['purchase_line_id', 'price_subtotal', 'price_total']
# BILL_PAY_READ = PAY_READ + ['move_id', 'payment_reference']


# class Migrator:

#     def __init__(self, env, cfg):
#         self.env = env
#         self.cfg = cfg
#         self.company = cfg.company_id
#         self.rcid = cfg.remote_company_id.remote_id
#         self.rc = RemoteClient(cfg.url, cfg.database, cfg.sudo().api_key, self.rcid,
#                                all_company_ids=[c.remote_id for c in cfg.remote_company_ids])
#         self.Map = env['migration.map'].sudo()
#         self.reset()

#     def reset(self):
#         self.cache, self.memo = {}, {}
#         self._docs = []
#         self.notes, self.created, self.warnings, self.last_name = [], 0, 0, ''
#         self._users_to_archive = set()
#         self._employees_in_progress = set()

#     # ------------------------------------------------------------------ utils
#     @staticmethod
#     def remote_model(jtype):
#         return {
#             'contacts': 'res.partner',
#             'products': 'product.product',
#             'employees': 'hr.employee',
#             'expense_categories': 'product.product',
#             'expenses': 'hr.expense',
#             'sales': 'sale.order',
#             'purchase': 'purchase.order',
#         }[jtype]

#     def remote_domain(self, jtype, date_from, date_to):
#         """Returns (model, domain, order, active_test) to list the Odoo 19 ids of a job."""
#         co = ['|', ('company_id', '=', False), ('company_id', '=', self.rcid)]
#         if jtype == 'contacts':
#             dom = list(co)
#             if self.cfg.partner_scope == 'customers' and 'customer_rank' in self.rc.fields('res.partner'):
#                 dom.append(('customer_rank', '>', 0))
#             return 'res.partner', dom, 'id', True
#         if jtype == 'products':
#             return 'product.product', list(co), 'id', True
#         if jtype == 'employees':
#             fields_ = self.rc.fields('hr.employee')
#             dom = list(co) if 'company_id' in fields_ else []
#             return 'hr.employee', dom, 'id', False
#         if jtype == 'expense_categories':
#             fields_ = self.rc.fields('product.product')
#             flag = next((f for f in ('can_be_expensed', 'hr_expense_ok') if f in fields_), None)
#             if not flag:
#                 raise UserError(_('Odoo 19 does not expose can_be_expensed / hr_expense_ok on product.product. Check that the Expenses app is installed and the API user can read product fields.'))
#             dom = list(co) if 'company_id' in fields_ else []
#             dom.append((flag, '=', True))
#             return 'product.product', dom, 'id', False
#         if jtype == 'expenses':
#             fields_ = self.rc.fields('hr.expense')
#             if 'date' not in fields_ or 'company_id' not in fields_:
#                 raise UserError(_('The Odoo 19 hr.expense model is missing date or company_id. Check the Expenses app and API access.'))
#             if not date_from or not date_to:
#                 raise UserError(_('Please set the expense date range.'))
#             return 'hr.expense', [
#                 ('company_id', '=', self.rcid),
#                 ('date', '>=', str(date_from)),
#                 ('date', '<=', str(date_to)),
#             ], 'date, id', False
#         if jtype == 'purchase':
#             if not date_from or not date_to:
#                 raise UserError(_('Please set the purchase order date range.'))
#             return 'purchase.order', [
#                 ('company_id', '=', self.rcid),
#                 ('date_order', '>=', '%s 00:00:00' % date_from),
#                 ('date_order', '<=', '%s 23:59:59' % date_to),
#             ], 'date_order, id', False
#         return 'sale.order', [
#             ('company_id', '=', self.rcid),
#             ('date_order', '>=', '%s 00:00:00' % date_from),
#             ('date_order', '<=', '%s 23:59:59' % date_to),
#         ], 'date_order, id', False

#     def lf(self, model, *cands):
#         fields_ = self.env[model]._fields
#         return next((c for c in cands if c in fields_), None)

#     def plain(self, model, data, names):
#         """Copy scalar values from a remote read to vals, only for fields that exist locally."""
#         local = self.env[model]._fields
#         vals = {}
#         for n in names:
#             if n in data and n in local and data[n] is not None and local[n].type not in (
#                     'many2one', 'one2many', 'many2many', 'binary', 'html'):
#                 vals[n] = data[n]
#         return vals

#     def _note(self, msg):
#         self.notes.append(msg)

#     def _warn(self, msg):
#         self.warnings += 1
#         self.notes.append('WARNING: ' + msg)

#     def _memo(self, key, fn):
#         if key not in self.memo:
#             self.memo[key] = fn()
#         return self.memo[key]

#     def _mapped(self, rmodel, remote_id):
#         key = (rmodel, remote_id)
#         rec = self.cache.get(key)
#         if rec is not None and rec.exists():
#             return rec
#         m = self.Map.search([('config_id', '=', self.cfg.id), ('remote_model', '=', rmodel),
#                              ('remote_id', '=', remote_id)], limit=1)
#         if not m:
#             return None
#         rec = self.env[m.local_model].with_context(active_test=False).browse(m.local_id).exists()
#         if not rec:
#             m.unlink()
#             return None
#         self.cache[key] = rec
#         return rec

#     def _link(self, rmodel, remote_id, rec):
#         if not self.Map.search_count([('config_id', '=', self.cfg.id), ('remote_model', '=', rmodel),
#                                       ('remote_id', '=', remote_id)]):
#             self.Map.create({'config_id': self.cfg.id, 'remote_model': rmodel, 'remote_id': remote_id,
#                              'local_model': rec._name, 'local_id': rec.id})
#         self.cache[(rmodel, remote_id)] = rec

#     def _sql(self, query, params):
#         self.env.flush_all()
#         self.env.cr.execute(query, params)
#         self.env.invalidate_all()

#     # ------------------------------------------------------- master data maps
#     def country(self, remote_id):
#         if not remote_id:
#             return self.env['res.country']

#         def f():
#             code = self.rc.read_one('res.country', remote_id, ['code'])['code']
#             return self.env['res.country'].search([('code', '=', code)], limit=1)
#         return self._memo(('country', remote_id), f)

#     def state(self, remote_id):
#         if not remote_id:
#             return self.env['res.country.state']

#         def f():
#             d = self.rc.read_one('res.country.state', remote_id, ['code', 'country_id'])
#             country = self.country(rid(d.get('country_id')))
#             return self.env['res.country.state'].search(
#                 [('code', '=', d['code']), ('country_id', '=', country.id)], limit=1)
#         return self._memo(('state', remote_id), f)

#     def currency(self, remote_id):
#         def f():
#             name = self.rc.read_one('res.currency', remote_id, ['name'])['name']
#             cur = self.env['res.currency'].with_context(active_test=False).search([('name', '=', name)], limit=1)
#             if not cur:
#                 raise UserError(_('Currency %s does not exist in Odoo 20.', name))
#             if not cur.active:
#                 cur.sudo().active = True
#                 self._note(_('Currency %s activated', name))
#             return cur
#         return self._memo(('currency', remote_id), f)

#     def categ(self, remote_id):
#         def f():
#             full = self.rc.read_one('product.category', remote_id, ['complete_name'])['complete_name']
#             Cat, parent = self.env['product.category'], self.env['product.category']
#             for part in [p.strip() for p in full.split(' / ')]:
#                 cat = Cat.search([('name', '=', part), ('parent_id', '=', parent.id or False)], limit=1)
#                 if not cat:
#                     cat = Cat.create({'name': part, 'parent_id': parent.id or False})
#                     self._note(_('Product category created: %s', cat.complete_name))
#                 parent = cat
#             return parent
#         return self._memo(('categ', remote_id), f)

#     def uom(self, remote_id):
#         def f():
#             U = self.env['uom.uom'].with_context(active_test=False)
#             d = self.rc.read_one('uom.uom', remote_id, ['name', 'factor', 'factor_inv', 'rounding', 'uom_type',
#                                                         'category_id', 'relative_factor', 'relative_uom_id'])
#             u = U.search([('name', '=', d['name'])], limit=1)
#             if u:
#                 if not u.active:
#                     u.sudo().active = True
#                 return u
#             local, vals = U._fields, {'name': d['name']}
#             try:
#                 with self.env.cr.savepoint():
#                     for n in ('factor', 'factor_inv', 'rounding', 'uom_type', 'relative_factor'):
#                         if n in d and n in local and d[n] is not None:
#                             vals[n] = d[n]
#                     if d.get('category_id') and 'category_id' in local:
#                         cat_model = local['category_id'].comodel_name
#                         remote_rel = self.rc.fields('uom.uom')['category_id']['relation']
#                         cname = self.rc.read_one(remote_rel, rid(d['category_id']), ['name'])['name']
#                         Cat = self.env[cat_model]
#                         cat = Cat.search([('name', '=', cname)], limit=1) or Cat.create({'name': cname})
#                         vals['category_id'] = cat.id
#                     if d.get('relative_uom_id') and 'relative_uom_id' in local and rid(d['relative_uom_id']) != remote_id:
#                         vals['relative_uom_id'] = self.uom(rid(d['relative_uom_id'])).id
#                     u = U.create(vals)
#                 self._note(_('Unit of measure created: %s', u.name))
#                 return u
#             except Exception as exc:  # noqa
#                 self._warn(_('Could not create UoM %(n)s (%(e)s); using Units.', n=d['name'], e=exc))
#                 return self.env.ref('uom.product_uom_unit')
#         return self._memo(('uom', remote_id), f)

#     def tax(self, remote_id):
#         def f():
#             available = self.rc.fields('account.tax')
#             fields = [
#                 'name', 'type_tax_use', 'amount', 'amount_type', 'price_include',
#                 'price_include_override', 'include_base_amount', 'description',
#                 'children_tax_ids', 'sequence', 'is_base_affected', 'tax_group_id',
#                 'country_id', 'active'
#             ]
#             d = self.rc.read_one('account.tax', remote_id, [n for n in fields if n in available])
#             T = self.env['account.tax'].with_context(active_test=False)

#             # --- Try to find an existing matching tax first (preferred) ---
#             domain = [
#                 ('company_id', '=', self.company.id),
#                 ('type_tax_use', '=', d.get('type_tax_use')),
#                 ('amount_type', '=', d.get('amount_type')),
#                 ('name', '=', d['name']),
#             ]
#             if d.get('amount_type') != 'group':
#                 domain.append(('amount', '=', d.get('amount')))

#             t = T.search(domain, limit=1)

#             # Fallback: try without exact name (common for GST variants)
#             if not t and d.get('amount_type') == 'group':
#                 t = T.search([
#                     ('company_id', '=', self.company.id),
#                     ('type_tax_use', '=', d.get('type_tax_use')),
#                     ('amount_type', '=', 'group'),
#                     ('name', 'ilike', '18% GST'),
#                 ], limit=1)

#             children = []
#             if d.get('amount_type') == 'group':
#                 children = [self.tax(i).id for i in rids(d.get('children_tax_ids'))]
#                 if not children:
#                     self._warn(_('Source group tax %s has no child taxes.', d['name']))

#             if t:
#                 # Repair empty group if needed
#                 if d.get('amount_type') == 'group' and children:
#                     if not t.children_tax_ids:
#                         t.write({'children_tax_ids': [(6, 0, children)]})
#                         self._note(_('Repaired empty tax group: %s', t.name))
#                     elif set(t.children_tax_ids.ids) != set(children):
#                         self._warn(_('Tax group %s has different children; review manually.', t.name))
#                 return t

#             # --- Create new tax only if nothing matches ---
#             vals = self.plain('account.tax', d, [n for n in fields if n not in ('children_tax_ids', 'tax_group_id')])
#             vals['company_id'] = self.company.id
#             vals['active'] = True

#             if d.get('amount_type') == 'group' and children:
#                 vals['children_tax_ids'] = [(6, 0, children)]

#             # Try to set a reasonable tax group
#             if 'tax_group_id' in T._fields:
#                 TaxGroup = self.env['account.tax.group']
#                 tg = TaxGroup.search([('name', 'ilike', 'GST')], limit=1) or \
#                      TaxGroup.search([], limit=1)
#                 if tg:
#                     vals['tax_group_id'] = tg.id

#             t = T.create(vals)
#             self._note(_('Tax created: %s (PLEASE CHECK accounts & repartition lines)', t.name))
#             return t

#         return self._memo(('tax', remote_id), f)

#     def job_number(self, value):
#         """Resolve the source job number to a company analytic account."""
#         if not value or not str(value).strip():
#             return False
#         value = str(value).strip()

#         def f():
#             A = self.env['account.analytic.account'].with_context(active_test=False)
#             accounts = A.search([
#                 ('name', '=', value),
#                 ('company_id', '=', self.company.id)
#             ], limit=2)

#             if len(accounts) > 1:
#                 raise UserError(_('Multiple analytic accounts match job number %s', value))
#             if accounts:
#                 return accounts

#             vals = {
#                 'name': value,
#                 'company_id': self.company.id,
#             }

#             # Odoo 20 requires plan_id
#             if 'plan_id' in A._fields:
#                 Plan = self.env['account.analytic.plan']
#                 plan = Plan.search([('company_id', 'in', [False, self.company.id])], limit=1)
#                 if not plan:
#                     plan = Plan.create({
#                         'name': 'Default',
#                         'company_id': self.company.id,
#                     })
#                     self._note(_('Analytic plan created: Default'))
#                 vals['plan_id'] = plan.id

#             account = A.create(vals)
#             self._note(_('Job Number created: %s', value))
#             return account

#         return self._memo(('job_number', value), f)

#     def taxes(self, remote_ids):
#         return [self.tax(i).id for i in rids(remote_ids)]

#     def payment_term(self, remote_id):
#         def f():
#             d = self.rc.read_one('account.payment.term', remote_id, ['name', 'line_ids'])
#             T = self.env['account.payment.term'].with_context(active_test=False)
#             t = T.search([('name', '=', d['name']), ('company_id', 'in', [False, self.company.id])], limit=1)
#             if t:
#                 return t
#             t = T.create({'name': d['name'], 'company_id': self.company.id})
#             try:
#                 with self.env.cr.savepoint():
#                     lines = self.rc.read('account.payment.term.line', rids(d.get('line_ids')), ['nb_days'])
#                     if len(lines) == 1 and t.line_ids and 'nb_days' in t.line_ids[0]._fields:
#                         t.line_ids[0].write({'nb_days': lines[0].get('nb_days') or 0})
#             except Exception:  # noqa
#                 pass
#             self._note(_('Payment term created: %s (verify its lines)', t.name))
#             return t
#         return self._memo(('term', remote_id), f)

#     def user(self, remote_id):
#         def f():
#             d = self.rc.read_one('res.users', remote_id, ['login', 'name', 'email'])
#             U = self.env['res.users'].sudo().with_context(active_test=False)
#             u = U.search([('login', '=', d['login'])], limit=1)
#             if u:
#                 if not u.active:
#                     u.write({'active': True})
#                     self._users_to_archive.add(u.id)
#                     self._note(
#                         _('Archived salesperson temporarily activated: %s', u.name)
#                     )
#                 return u

#             u = U.create({
#                 'name': d['name'],
#                 'login': d['login'],
#                 'email': d.get('email') or d['login'],
#                 'active': True,
#                 'company_id': self.company.id,
#                 'company_ids': [(6, 0, [self.company.id])]
#             })

#             self._users_to_archive.add(u.id)

#             self._note(
#                 _('Salesperson created temporarily active: %s', u.name)
#             )
#             return u

#         return self._memo(('user', remote_id), f)

#     # def user(self, remote_id):
#     #     def f():
#     #         d = self.rc.read_one('res.users', remote_id, ['login', 'name', 'email'])
#     #         U = self.env['res.users'].sudo().with_context(active_test=False)
#     #         u = U.search([('login', '=', d['login'])], limit=1)
#     #         if u:
#     #             return u
#     #         u = U.create({'name': d['name'], 'login': d['login'], 'email': d.get('email') or d['login'],
#     #                       'active': False, 'company_id': self.company.id,
#     #                       'company_ids': [(6, 0, [self.company.id])]})
#     #         self._note(_('Salesperson created (archived, no login): %s', u.name))
#     #         return u
#     #     return self._memo(('user', remote_id), f)

#     def pricelist(self, remote_id):
#         def f():
#             d = self.rc.read_one('product.pricelist', remote_id, ['name', 'currency_id'])
#             P = self.env['product.pricelist'].with_context(active_test=False)
#             p = P.search([('name', '=', d['name']), ('company_id', 'in', [False, self.company.id])], limit=1)
#             if p:
#                 return p
#             vals = {'name': d['name'], 'company_id': self.company.id}
#             if d.get('currency_id'):
#                 vals['currency_id'] = self.currency(rid(d['currency_id'])).id
#             p = P.create(vals)
#             self._note(_('Pricelist created: %s (prices rules not copied)', p.name))
#             return p
#         return self._memo(('pricelist', remote_id), f)

#     def warehouse(self, remote_id):
#         def f():
#             W = self.env['stock.warehouse']
#             if remote_id:
#                 d = self.rc.read_one('stock.warehouse', remote_id, ['name', 'code'])
#                 w = W.search([('company_id', '=', self.company.id), '|', ('name', '=', d['name']),
#                               ('code', '=', d['code'])], limit=1)
#                 if w:
#                     return w
#             return W.search([('company_id', '=', self.company.id)], limit=1)
#         return self._memo(('wh', remote_id), f)

#     def journal(self, remote_id):
#         def f():
#             d = self.rc.read_one('account.journal', remote_id, ['name', 'code', 'type'])
#             J = self.env['account.journal']
#             dom = [('company_id', '=', self.company.id)]
#             j = (J.search(dom + [('code', '=', d['code'])], limit=1)
#                  or J.search(dom + [('name', '=', d['name'])], limit=1)
#                  or J.search(dom + [('type', '=', d['type'])], limit=1))
#             if not j:
#                 raise UserError(_('No %(t)s journal found in Odoo 20 for company %(c)s.',
#                                   t=d['type'], c=self.company.name))
#             return j
#         return self._memo(('journal', remote_id), f)

#     def account(self, remote_id):
#         if not remote_id:
#             return self.env['account.account']

#         def f():
#             code = self.rc.read_one('account.account', remote_id, ['code'])['code']
#             return self.env['account.account'].search([('code', '=', code)], limit=1)
#         return self._memo(('account', remote_id), f)

#     def partner_tags(self, remote_ids):
#         ids = []
#         Tag = self.env['res.partner.category']
#         for d in self.rc.read('res.partner.category', rids(remote_ids), ['name']):
#             tag = Tag.search([('name', '=', d['name'])], limit=1) or Tag.create({'name': d['name']})
#             ids.append(tag.id)
#         return ids

#     # ------------------------------------------------------------- partners
#     @staticmethod
#     def _norm(text):
#         return ' '.join((text or '').split()).casefold()

#     @staticmethod
#     def _esc_like(text):
#         return (text or '').replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')

#     def _match_partner(self, P, cdom, d, parent):
#         """Match an Odoo 19 contact to Odoo 20 by DISPLAY NAME (no email/VAT guessing)."""
#         remote_disp = self._norm(d.get('display_name') or d['name'])
#         cands = P.search(cdom + [('name', '=ilike', self._esc_like(d['name']))])
#         cands = cands.filtered(lambda r: self._norm(r.display_name) == remote_disp)
#         if not cands:
#             return P.browse()
#         if parent:
#             same_parent = cands.filtered(lambda r: r.parent_id == parent)
#             if same_parent:
#                 cands = same_parent
#         same_type = cands.filtered(lambda r: r.is_company == bool(d.get('is_company')))
#         return (same_type or cands)[:1]

#     def partner(self, remote_id, create=True, _depth=0):
#         P = self.env['res.partner']
#         if not remote_id:
#             return P
#         hit = self._mapped('res.partner', remote_id)
#         if hit:
#             return hit
#         d = self.rc.read_one('res.partner', remote_id, PARTNER_READ)
#         self.last_name = self.last_name or d.get('name')
#         P = P.with_context(active_test=False)
#         cdom = ['|', ('company_id', '=', False), ('company_id', '=', self.company.id)]
#         parent = P.browse()
#         if rid(d.get('parent_id')) and _depth < 5:
#             parent = self.partner(rid(d['parent_id']), create=True, _depth=_depth + 1)
#         match = self._match_partner(P, cdom, d, parent)
#         if match:
#             self._link('res.partner', remote_id, match)
#             self._note(_('Contact matched: %s', match.display_name))
#             return match
#         if not create:
#             raise UserError(_("Customer '%s' does not exist in Odoo 20 (auto-create is off).", d['name']))
#         vals = self.plain('res.partner', d, PARTNER_PLAIN)
#         vals['company_id'] = self.company.id if rid(d.get('company_id')) else False
#         if parent:
#             vals['parent_id'] = parent.id
#         country = self.country(rid(d.get('country_id')))
#         if country:
#             vals['country_id'] = country.id
#         st = self.state(rid(d.get('state_id')))
#         if st:
#             vals['state_id'] = st.id
#         if rid(d.get('user_id')):
#             vals['user_id'] = self.user(rid(d['user_id'])).id
#         if d.get('lang') and self.env['res.lang'].search_count([('code', '=', d['lang'])]):
#             vals['lang'] = d['lang']
#         if d.get('category_id'):
#             vals['category_id'] = [(6, 0, self.partner_tags(d['category_id']))]
#         if rid(d.get('property_payment_term_id')) and 'property_payment_term_id' in P._fields:
#             vals['property_payment_term_id'] = self.payment_term(rid(d['property_payment_term_id'])).id
#         rec = P.create(vals)
#         self._link('res.partner', remote_id, rec)
#         self.created += 1
#         self._note(_('Contact created: %s', rec.display_name))
#         return rec

#     # -------------------------------------------------------- HR master data
#     def department(self, remote_id, _depth=0):
#         Department = self.env['hr.department'].with_context(active_test=False)
#         if not remote_id:
#             return Department
#         hit = self._mapped('hr.department', remote_id)
#         if hit:
#             return hit
#         d = self.rc.read_one('hr.department', remote_id, ['name', 'parent_id', 'company_id'])
#         parent = Department.browse()
#         if rid(d.get('parent_id')) and _depth < 5:
#             parent = self.department(rid(d['parent_id']), _depth + 1)
#         domain = [('name', '=', d.get('name') or '')]
#         if 'company_id' in Department._fields:
#             domain.append(('company_id', 'in', [False, self.company.id]))
#         if 'parent_id' in Department._fields:
#             domain.append(('parent_id', '=', parent.id or False))
#         rec = Department.search(domain, limit=1)
#         if not rec:
#             vals = {'name': d.get('name') or _('Imported Department')}
#             if 'company_id' in Department._fields:
#                 vals['company_id'] = self.company.id if rid(d.get('company_id')) else False
#             if parent and 'parent_id' in Department._fields:
#                 vals['parent_id'] = parent.id
#             rec = Department.create(vals)
#             self._note(_('Department created: %s', rec.display_name))
#         self._link('hr.department', remote_id, rec)
#         return rec

#     def job_position(self, remote_id):
#         Job = self.env['hr.job'].with_context(active_test=False)
#         if not remote_id:
#             return Job
#         hit = self._mapped('hr.job', remote_id)
#         if hit:
#             return hit
#         d = self.rc.read_one('hr.job', remote_id, ['name', 'department_id', 'company_id'])
#         name = d.get('name') or _('Imported Job Position')
#         domain = [('name', '=', name)]
#         if 'company_id' in Job._fields:
#             domain.append(('company_id', 'in', [False, self.company.id]))
#         department = self.department(rid(d.get('department_id'))) if rid(d.get('department_id')) else Job.browse()
#         if department and 'department_id' in Job._fields:
#             domain.append(('department_id', '=', department.id))
#         rec = Job.search(domain, limit=1)
#         if not rec:
#             vals = {'name': name}
#             if 'company_id' in Job._fields:
#                 vals['company_id'] = self.company.id if rid(d.get('company_id')) else False
#             if department and 'department_id' in Job._fields:
#                 vals['department_id'] = department.id
#             rec = Job.create(vals)
#             self._note(_('Job position created: %s', rec.name))
#         self._link('hr.job', remote_id, rec)
#         return rec

#     def _existing_employee_user(self, remote_user_id):
#         if not remote_user_id:
#             return self.env['res.users']
#         d = self.rc.read_one('res.users', remote_user_id, ['login'])
#         if not d.get('login'):
#             return self.env['res.users']
#         return self.env['res.users'].sudo().with_context(active_test=False).search(
#             [('login', '=', d['login'])], limit=1)

#     def employee(self, remote_id, _depth=0):
#         Employee = self.env['hr.employee'].with_context(active_test=False)
#         if not remote_id:
#             return Employee
#         hit = self._mapped('hr.employee', remote_id)
#         if hit:
#             return hit
#         if remote_id in self._employees_in_progress:
#             self._warn(_('Circular employee manager reference at source employee #%s; manager link skipped.', remote_id))
#             return Employee

#         self._employees_in_progress.add(remote_id)
#         try:
#             d = self.rc.read_one('hr.employee', remote_id, EMPLOYEE_READ)
#             name = d.get('name') or d.get('display_name') or _('Imported Employee')
#             self.last_name = self.last_name or name

#             # Match by work email first. Fall back to name only when it is unique.
#             company_domain = [('company_id', 'in', [False, self.company.id])] if 'company_id' in Employee._fields else []
#             match = Employee.browse()
#             work_email = (d.get('work_email') or '').strip()
#             if work_email and 'work_email' in Employee._fields:
#                 candidates = Employee.search(company_domain + [('work_email', '=ilike', work_email)])
#                 if len(candidates) == 1:
#                     match = candidates
#             if not match:
#                 candidates = Employee.search(company_domain + [('name', '=ilike', name)])
#                 if len(candidates) == 1:
#                     match = candidates
#                 elif len(candidates) > 1:
#                     self._warn(_('Multiple Odoo 20 employees named %s; created a separate mapped employee instead of guessing.', name))

#             if match:
#                 self._link('hr.employee', remote_id, match)
#                 self._note(_('Employee matched: %s', match.display_name))
#                 return match

#             vals = self.plain('hr.employee', d, EMPLOYEE_PLAIN)
#             vals['name'] = name
#             if 'company_id' in Employee._fields:
#                 vals['company_id'] = self.company.id
#             if rid(d.get('department_id')) and 'department_id' in Employee._fields:
#                 try:
#                     vals['department_id'] = self.department(rid(d['department_id'])).id
#                 except Exception as exc:  # noqa
#                     self._warn(_('Department could not be mapped for %(e)s: %(x)s', e=name, x=exc))
#             if rid(d.get('job_id')) and 'job_id' in Employee._fields:
#                 try:
#                     vals['job_id'] = self.job_position(rid(d['job_id'])).id
#                 except Exception as exc:  # noqa
#                     self._warn(_('Job position could not be mapped for %(e)s: %(x)s', e=name, x=exc))
#             if rid(d.get('parent_id')) and 'parent_id' in Employee._fields and _depth < 5:
#                 try:
#                     manager = self.employee(rid(d['parent_id']), _depth + 1)
#                     if manager:
#                         vals['parent_id'] = manager.id
#                 except Exception as exc:  # noqa
#                     self._warn(_('Manager could not be mapped for %(e)s: %(x)s', e=name, x=exc))
#             if rid(d.get('user_id')) and 'user_id' in Employee._fields:
#                 try:
#                     user = self._existing_employee_user(rid(d['user_id']))
#                     if user:
#                         vals['user_id'] = user.id
#                 except Exception as exc:  # noqa
#                     self._warn(_('Related user could not be mapped for %(e)s: %(x)s', e=name, x=exc))
#             if d.get('category_ids') and 'category_ids' in Employee._fields:
#                 try:
#                     Category = self.env['hr.employee.category'].with_context(active_test=False)
#                     tag_ids = []
#                     for tag_data in self.rc.read('hr.employee.category', rids(d.get('category_ids')), ['name']):
#                         tag = Category.search([('name', '=', tag_data['name'])], limit=1)
#                         if not tag:
#                             tag = Category.create({'name': tag_data['name']})
#                         tag_ids.append(tag.id)
#                     if tag_ids:
#                         vals['category_ids'] = [(6, 0, tag_ids)]
#                 except Exception as exc:  # noqa
#                     self._warn(_('Employee tags could not be mapped for %(e)s: %(x)s', e=name, x=exc))

#             rec = Employee.create(vals)
#             self._link('hr.employee', remote_id, rec)
#             self.created += 1
#             self._note(_('Employee created: %s', rec.display_name))
#             return rec
#         finally:
#             self._employees_in_progress.discard(remote_id)

#     # ------------------------------------------------------------- products
#     def product(self, remote_id, create=True):
#         Prod = self.env['product.product']
#         if not remote_id:
#             return Prod
#         hit = self._mapped('product.product', remote_id)
#         d = self.rc.read_one('product.product', remote_id, PRODUCT_READ)
#         self.last_name = self.last_name or d.get('name')
#         if hit:
#             expense_flag = d.get('can_be_expensed')
#             if expense_flag is None:
#                 expense_flag = d.get('hr_expense_ok')
#             template = hit.product_tmpl_id
#             target_flag = next((f for f in ('can_be_expensed', 'hr_expense_ok') if f in template._fields), None)
#             if expense_flag and target_flag and not template[target_flag]:
#                 template.write({target_flag: True})
#                 self._note(_('Existing product enabled as an expense category: %s', hit.display_name))
#             return hit
#         Prod = Prod.with_context(active_test=False)
#         cdom = ['|', ('company_id', '=', False), ('company_id', '=', self.company.id)]
#         match = Prod.browse()
#         remote_disp = self._norm(d.get('display_name') or d['name'])
#         cands = Prod.search(cdom + [('name', '=ilike', self._esc_like(d['name']))])
#         cands = cands.filtered(lambda r: self._norm(r.display_name) == remote_disp)
#         if cands:
#             price = d.get('list_price') or 0.0
#             match = cands.filtered(lambda r: float_compare(r.list_price, price, precision_digits=2) == 0)[:1]
#             if not match:
#                 self._note(_('Same product name exists but with a different price (Odoo 20: %(a)s, Odoo 19: %(b)s); '
#                              'a new product is created.', a=cands[0].list_price, b=price))
#         if match:
#             expense_flag = d.get('can_be_expensed')
#             if expense_flag is None:
#                 expense_flag = d.get('hr_expense_ok')
#             tmpl = match.product_tmpl_id
#             target_flag = next((f for f in ('can_be_expensed', 'hr_expense_ok') if f in tmpl._fields), None)
#             if expense_flag and target_flag and not tmpl[target_flag]:
#                 tmpl.write({target_flag: True})
#                 self._note(_('Existing product enabled as an expense category: %s', match.display_name))
#             self._link('product.product', remote_id, match)
#             self._note(_('Product matched: %s', match.display_name))
#             return match
#         if not create:
#             raise UserError(_("Product '%s' does not exist in Odoo 20 (auto-create is off).", d['name']))
#         T = self.env['product.template']
#         vals = self.plain('product.template', d, PRODUCT_PLAIN)
#         vals['name'] = d['name']
#         vals['company_id'] = self.company.id if rid(d.get('company_id')) else False
#         expense_flag = d.get('can_be_expensed')
#         if expense_flag is None:
#             expense_flag = d.get('hr_expense_ok')
#         target_flag = next((f for f in ('can_be_expensed', 'hr_expense_ok') if f in T._fields), None)
#         if expense_flag is not None and target_flag:
#             vals[target_flag] = bool(expense_flag)
#         if rid(d.get('categ_id')):
#             vals['categ_id'] = self.categ(rid(d['categ_id'])).id
#         if rid(d.get('uom_id')):
#             vals['uom_id'] = self.uom(rid(d['uom_id'])).id
#         if rid(d.get('uom_po_id')) and 'uom_po_id' in T._fields:
#             vals['uom_po_id'] = self.uom(rid(d['uom_po_id'])).id
#         sale_tax = d.get('taxes_id') or d.get('tax_ids')
#         tax_field = self.lf('product.template', 'taxes_id', 'tax_ids')
#         if sale_tax and tax_field:
#             vals[tax_field] = [(6, 0, self.taxes(sale_tax))]
#         if d.get('supplier_taxes_id') and 'supplier_taxes_id' in T._fields:
#             vals['supplier_taxes_id'] = [(6, 0, self.taxes(d['supplier_taxes_id']))]
#         if vals.get('barcode') and Prod.search_count([('barcode', '=', vals['barcode'])]):
#             self._note(_('Barcode %s already used by another product, not copied', vals.pop('barcode')))
#         tmpl = T.create(vals)
#         rec = tmpl.product_variant_id
#         self._link('product.product', remote_id, rec)
#         self.created += 1
#         self._note(_('Product created: %s', rec.display_name))
#         return rec

#     # ------------------------------------------------------------ dispatcher
#     def migrate_one(self, jtype, remote_id):
#         """Returns (status, local record or None, message)."""
#         self.notes, self.created, self.warnings, self.last_name = [], 0, 0, ''
#         self._users_to_archive = set()
#         self._employees_in_progress = set()

#         try:
#             if jtype == 'contacts':
#                 return self._one_simple(
#                     'res.partner', remote_id, self.partner,
#                     _('Matched an existing contact')
#                 )

#             if jtype == 'products':
#                 return self._one_simple(
#                     'product.product', remote_id, self.product,
#                     _('Matched an existing product')
#                 )

#             if jtype == 'employees':
#                 return self._one_simple(
#                     'hr.employee', remote_id, self.employee,
#                     _('Matched an existing employee')
#                 )

#             if jtype == 'expense_categories':
#                 return self._one_expense_category(remote_id)

#             if jtype == 'expenses':
#                 return self._one_expense(remote_id)

#             if jtype == 'purchase':
#                 return self._one_purchase(remote_id)

#             return self._one_sale(remote_id)

#         finally:
#             if self._users_to_archive:
#                 users = self.env['res.users'].sudo().browse(
#                     list(self._users_to_archive)
#                 ).exists()

#                 users.write({'active': False})

#     def _one_simple(self, rmodel, remote_id, fn, matched_msg):
#         hit = self._mapped(rmodel, remote_id)
#         if hit:
#             self.last_name = hit.display_name
#             return 'skipped', hit, _('Already migrated')
#         rec = fn(remote_id)
#         self.last_name = rec.display_name
#         status = 'success' if self.created else 'skipped'
#         return status, rec, '; '.join(self.notes) or matched_msg

#     def _one_expense_category(self, remote_id):
#         hit = self._mapped('product.product', remote_id)
#         if hit:
#             # Products may have been migrated earlier, before the expense category
#             # job was run. Ensure the existing product is flagged for Expenses.
#             d = self.rc.read_one('product.product', remote_id, PRODUCT_READ)
#             flag = d.get('can_be_expensed')
#             if flag is None:
#                 flag = d.get('hr_expense_ok')
#             template = hit.product_tmpl_id
#             target_flag = next((f for f in ('can_be_expensed', 'hr_expense_ok') if f in template._fields), None)
#             if flag and target_flag and not template[target_flag]:
#                 template.write({target_flag: True})
#                 self.last_name = hit.display_name
#                 return 'success', hit, _('Existing product enabled as an expense category')
#             self.last_name = hit.display_name
#             return 'skipped', hit, _('Expense category already mapped')
#         return self._one_simple(
#             'product.product', remote_id, self.product,
#             _('Matched an existing expense category')
#         )

#     # --------------------------------------------------------------- expenses
#     def _one_expense(self, remote_id):
#         hit = self._mapped('hr.expense', remote_id)
#         if hit:
#             self.last_name = hit.display_name
#             return 'skipped', hit, _('Already migrated')

#         d = self.rc.read_one('hr.expense', remote_id, EXPENSE_READ)
#         self.last_name = d.get('name') or d.get('description') or '#%s' % remote_id
#         Expense = self.env['hr.expense'].with_context(active_test=False)

#         employee_id = rid(d.get('employee_id'))
#         if not employee_id:
#             raise UserError(_('Expense %s has no employee on Odoo 19.', self.last_name))
#         employee = self.employee(employee_id)
#         if not employee:
#             raise UserError(_('Could not map the employee for expense %s.', self.last_name))

#         product = self.product(rid(d.get('product_id')), create=True) if rid(d.get('product_id')) else self.env['product.product']
#         quantity = d.get('quantity') or 1.0
#         vals = {
#             'company_id': self.company.id,
#             'employee_id': employee.id,
#             'date': d.get('date') or False,
#             'quantity': quantity,
#         }
#         if product:
#             vals['product_id'] = product.id
#         if 'name' in Expense._fields and d.get('name'):
#             vals['name'] = d['name']
#         if 'description' in Expense._fields and d.get('description'):
#             vals['description'] = d['description']
#         if 'payment_mode' in Expense._fields and d.get('payment_mode') in ('own_account', 'company_account'):
#             vals['payment_mode'] = d['payment_mode']
#         if rid(d.get('currency_id')) and 'currency_id' in Expense._fields:
#             vals['currency_id'] = self.currency(rid(d['currency_id'])).id
#         if rid(d.get('vendor_id')) and 'vendor_id' in Expense._fields:
#             vals['vendor_id'] = self.partner(rid(d['vendor_id']), create=True).id
#         if d.get('tax_ids') and 'tax_ids' in Expense._fields:
#             vals['tax_ids'] = [(6, 0, self.taxes(d['tax_ids']))]
#         if rid(d.get('account_id')) and 'account_id' in Expense._fields:
#             account = self.account(rid(d['account_id']))
#             if account:
#                 vals['account_id'] = account.id

#         # Odoo 20 stores the amount in company currency and, where applicable,
#         # also stores the amount in the expense currency. Use the source fields
#         # when they exist; otherwise derive the total from unit amount x quantity.
#         source_total = d.get('total_amount')
#         if source_total is None:
#             source_total = d.get('amount_total')
#         if source_total is None:
#             unit_amount = d.get('unit_amount')
#             if unit_amount is None:
#                 unit_amount = d.get('price_unit')
#             if unit_amount is not None:
#                 source_total = unit_amount * quantity
#         if source_total is not None and 'total_amount' in Expense._fields:
#             vals['total_amount'] = source_total
#         source_currency_total = d.get('total_amount_currency')
#         if source_currency_total is not None and 'total_amount_currency' in Expense._fields:
#             vals['total_amount_currency'] = source_currency_total

#         # Preserve approval outcome where the target has the same approval states.
#         source_approval = d.get('approval_state')
#         if source_approval not in ('submitted', 'approved', 'refused'):
#             source_state = d.get('state')
#             source_approval = {
#                 'submitted': 'submitted',
#                 'approved': 'approved', 'done': 'approved', 'paid': 'approved',
#                 'posted': 'approved', 'in_payment': 'approved',
#                 'refused': 'refused',
#             }.get(source_state)
#         if source_approval and 'approval_state' in Expense._fields:
#             allowed = Expense._fields['approval_state'].selection
#             if callable(allowed):
#                 try:
#                     allowed = allowed(Expense)
#                 except TypeError:
#                     allowed = []
#             allowed_values = {v for v, _label in allowed} if isinstance(allowed, (list, tuple)) else set()
#             if source_approval in allowed_values:
#                 vals['approval_state'] = source_approval
#         if d.get('approval_date') and 'approval_date' in Expense._fields:
#             vals['approval_date'] = d['approval_date']

#         # Do not recreate posted journal entries or payment transactions here.
#         # Approval state can be retained, but finance settlement is not recreated.
#         with self.env.cr.savepoint():
#             rec = Expense.create(vals)
#         self._link('hr.expense', remote_id, rec)
#         self.created += 1
#         self._note(_('Expense created: %s', rec.display_name))
#         if d.get('state') in ('paid', 'in_payment', 'posted', 'done'):
#             self._warn(_('Source expense was %s; approval status was retained where possible, but its journal entry/payment was not recreated.', d.get('state')))
#         if self.cfg.copy_attachments:
#             try:
#                 with self.env.cr.savepoint():
#                     self._copy_attachments('hr.expense', remote_id, rec)
#             except Exception as exc:  # noqa
#                 self._warn(_('Expense attachments not fully copied: %s', exc))
#         status = 'warning' if self.warnings else 'success'
#         return status, rec, '; '.join(self.notes) or _('Expense migrated')

#     # ----------------------------------------------------------- sale order
#     def _one_sale(self, remote_id):
#         rc = self.rc
#         so = rc.read_one('sale.order', remote_id, SO_READ + self._extra_names('order'))
#         self.last_name = so.get('name')
#         SO = self.env['sale.order'].with_context(active_test=False)
#         rlines = sorted(rc.read('sale.order.line', rids(so.get('order_line')), SOL_READ),
#                         key=lambda l: (l.get('sequence') or 0, l['id']))
#         order = self._mapped('sale.order', remote_id)
#         new_order = False
#         if not order:
#             dup = SO.search([('name', '=', so['name']), ('company_id', '=', self.company.id)], limit=1)
#             if dup:
#                 return 'skipped', dup, _('An order with this number already exists in Odoo 20 (not migrated by this tool); left untouched.')
#             order = self._create_order(so, rlines)
#             new_order = True
#         line_map = {l['id']: self._mapped('sale.order.line', l['id']) for l in rlines}
#         if not new_order:
#             try:
#                 with self.env.cr.savepoint():
#                     if self._apply_line_taxes(rlines, line_map):
#                         self.created += 1
#                     if abs((so.get('amount_total') or 0) - order.amount_total) > 0.05:
#                         self._warn(_('Total differs: Odoo 19 %(a)s vs Odoo 20 %(b)s',
#                                      a=so.get('amount_total'), b=order.amount_total))
#             except Exception as exc:  # noqa
#                 self._warn(_('Could not re-apply taxes: %s', exc))
#         self._docs = []
#         for label, step in ((_('delivery orders'), self._pickings), (_('invoices'), self._invoices),
#                             (_('attachments'), self._attachments_step)):
#             try:
#                 with self.env.cr.savepoint():
#                     step(so, order, line_map)
#             except Exception as exc:  # noqa
#                 self._warn(_('%(l)s not fully migrated: %(e)s', l=label, e=exc))
#         self._sync_sale_status(so, order, rlines, line_map)
#         status = 'warning' if self.warnings else ('success' if (new_order or self.created) else 'skipped')
#         return status, order, '; '.join(self.notes) or _('Already migrated')

#     def _create_order(self, so, rlines):
#         partner = self.partner(rid(so['partner_id']), create=self.cfg.create_missing)
#         vals = {
#             'name': so['name'], 'company_id': self.company.id, 'partner_id': partner.id,
#             'date_order': so.get('date_order'), 'validity_date': so.get('validity_date') or False,
#             'client_order_ref': so.get('client_order_ref') or False, 'origin': so.get('origin') or False,
#             'note': so.get('note') or False, 'commitment_date': so.get('commitment_date') or False,
#         }
#         for f in ('partner_invoice_id', 'partner_shipping_id'):
#             if rid(so.get(f)) and f in self.env['sale.order']._fields:
#                 vals[f] = self.partner(rid(so[f]), create=True).id
#         if rid(so.get('user_id')):
#             vals['user_id'] = self.user(rid(so['user_id'])).id
#         if rid(so.get('payment_term_id')):
#             vals['payment_term_id'] = self.payment_term(rid(so['payment_term_id'])).id
#         if rid(so.get('pricelist_id')) and 'pricelist_id' in self.env['sale.order']._fields:
#             vals['pricelist_id'] = self.pricelist(rid(so['pricelist_id'])).id
#         if rid(so.get('currency_id')):
#             vals['currency_id'] = self.currency(rid(so['currency_id'])).id
#         wh = self.warehouse(rid(so.get('warehouse_id')))
#         if wh:
#             vals['warehouse_id'] = wh.id
#         vals.update(self._extra_vals('sale.order', so, self.cfg.extra_order_fields))
#         vals['order_line'] = [(0, 0, self._sol_vals(l)) for l in rlines]
#         order = self.env['sale.order'].create(vals)
#         for rl, ll in zip(rlines, order.order_line.sorted('id')):
#             self._link('sale.order.line', rl['id'], ll)
#         self._link('sale.order', so['id'], order)
#         line_map_new = {rl['id']: ll for rl, ll in zip(rlines, order.order_line.sorted('id'))}
#         self._apply_line_taxes(rlines, line_map_new)
#         # keep the original state, WITHOUT running confirmation (no auto delivery/invoice)
#         write = {'state': so['state']}
#         if so.get('locked') is not None and 'locked' in order._fields:
#             write['locked'] = so['locked']
#         order.write(write)
#         self.created += 1
#         self._note(_('Sale order created %(n)s (state %(s)s)', n=order.name, s=order.state))
#         if abs((so.get('amount_total') or 0) - order.amount_total) > 0.05:
#             self._warn(_('Total differs: Odoo 19 %(a)s vs Odoo 20 %(b)s', a=so.get('amount_total'), b=order.amount_total))
#         return order

#     def _extra_names(self, kind):
#         csv = self.cfg.extra_order_fields if kind == 'order' else self.cfg.extra_invoice_fields
#         return [n.strip() for n in (csv or '').split(',') if n.strip()]

#     def _extra_vals(self, model, remote_rec, csv):
#         """Copy user-chosen custom fields (same technical name on both sides)."""
#         vals = {}
#         local = self.env[model]._fields
#         rmodel = {'sale.order': 'sale.order', 'account.move': 'account.move'}[model]
#         for n in [x.strip() for x in (csv or '').split(',') if x.strip()]:
#             if n not in local:
#                 self._warn(_('Extra field %(f)s does not exist on %(m)s in Odoo 20', f=n, m=model))
#                 continue
#             if n not in remote_rec:
#                 self._warn(_('Extra field %(f)s does not exist on %(m)s in Odoo 19', f=n, m=model))
#                 continue
#             val, f = remote_rec[n], local[n]
#             if f.type == 'many2one':
#                 if not rid(val):
#                     continue
#                 if isinstance(val, (list, tuple)) and len(val) > 1:
#                     name = val[1]
#                 else:
#                     rel = self.rc.fields(rmodel)[n]['relation']
#                     name = self.rc.read_one(rel, rid(val), ['display_name'])['display_name']
#                 found = self.env[f.comodel_name].name_search(name, operator='=', limit=1) \
#                     or self.env[f.comodel_name].name_search(name, limit=1)
#                 if found:
#                     vals[n] = found[0][0]
#                 else:
#                     self._warn(_('Extra field %(f)s: "%(v)s" not found in Odoo 20', f=n, v=name))
#             elif f.type in ('one2many', 'many2many', 'binary'):
#                 self._warn(_('Extra field %s has an unsupported type', n))
#             elif val is not None:
#                 vals[n] = val
#         return vals

#     # ------------------------------------------------------------ attachments
#     def _attachments_step(self, so, order, line_map):
#         if not self.cfg.copy_attachments:
#             return
#         for rmodel, remote_id, rec in [('sale.order', so['id'], order)] + self._docs:
#             try:
#                 with self.env.cr.savepoint():
#                     self._copy_attachments(rmodel, remote_id, rec)
#             except Exception as exc:  # noqa
#                 self._warn(_('Attachments of %(n)s not fully copied: %(e)s', n=rec.display_name, e=exc))

#     def _copy_attachments(self, rmodel, remote_id, rec):
#         rc = self.rc
#         dom = [('res_model', '=', rmodel), ('res_id', '=', remote_id), ('type', '=', 'binary')]
#         if rmodel == 'account.move':   # also the generated invoice PDF
#             dom += ['|', ('res_field', '=', False), ('res_field', '=', 'invoice_pdf_report_file')]
#         else:
#             dom += [('res_field', '=', False)]
#         ids = rc.search('ir.attachment', dom)
#         if not ids:
#             return
#         limit = (self.cfg.attachment_max_mb or 10) * 1024 * 1024
#         Att = self.env['ir.attachment']
#         copied = 0
#         for a in rc.read('ir.attachment', ids, ['name', 'mimetype', 'file_size', 'description']):
#             if self._mapped('ir.attachment', a['id']):
#                 continue
#             if (a.get('file_size') or 0) > limit:
#                 self._warn(_('File %(f)s skipped: larger than %(m)s MB', f=a['name'], m=self.cfg.attachment_max_mb))
#                 continue
#             datas = rc.read_one('ir.attachment', a['id'], ['datas']).get('datas')
#             if not datas:
#                 continue
#             new = Att.create({'name': a['name'], 'datas': datas, 'mimetype': a.get('mimetype') or False,
#                               'description': a.get('description') or False, 'type': 'binary',
#                               'res_model': rec._name, 'res_id': rec.id})
#             self._link('ir.attachment', a['id'], new)
#             copied += 1
#         if copied:
#             self.created += 1
#             self._note(_('%(n)s file(s) attached to %(r)s', n=copied, r=rec.display_name))

#     def _line_tax_ids(self, l):
#         return self.taxes(l.get('tax_ids') or l.get('tax_id'))

#     def _apply_line_taxes(self, rlines, line_map):
#         """Make sure every order line carries the Odoo 19 taxes (Odoo may recompute taxes from the product)."""
#         tax_f = self.lf('sale.order.line', 'tax_ids', 'tax_id')
#         fixed, names = 0, set()
#         for l in rlines:
#             ll = line_map.get(l['id'])
#             if not ll or l.get('display_type'):
#                 continue
#             want = set(self._line_tax_ids(l))
#             names.update('%s (%s)' % (self.tax(i).name, self.tax(i).amount) for i in want)
#             if want != set(ll[tax_f].ids):
#                 ll.write({tax_f: [(6, 0, list(want))]})
#                 fixed += 1
#         if fixed:
#             self._note(_('Taxes re-applied on %(n)s line(s): %(t)s', n=fixed, t=', '.join(sorted(names))))
#         elif names:
#             self._note(_('Taxes: %s', ', '.join(sorted(names))))
#         return fixed

#     def _sol_vals(self, l):
#         vals = {'sequence': l.get('sequence') or 10, 'name': l.get('name') or '/',
#                 'display_type': l.get('display_type') or False}
#         if vals['display_type']:
#             return vals
#         prod = self.product(rid(l.get('product_id')), create=self.cfg.create_missing)
#         if prod:
#             vals['product_id'] = prod.id
#         vals.update(product_uom_qty=l.get('product_uom_qty') or 0.0, price_unit=l.get('price_unit') or 0.0,
#                     discount=l.get('discount') or 0.0)
#         tax_f = self.lf('sale.order.line', 'tax_ids', 'tax_id')
#         vals[tax_f] = [(6, 0, self.taxes(l.get('tax_ids') or l.get('tax_id')))]
#         uom_f = self.lf('sale.order.line', 'product_uom_id', 'product_uom')
#         ruom = rid(l.get('product_uom_id') or l.get('product_uom'))
#         if ruom:
#             vals[uom_f] = self.uom(ruom).id
#         return vals

#     def _sync_sale_status(self, so, order, rlines, line_map):
#         for l in rlines:
#             ll = line_map.get(l['id'])
#             if ll and l.get('qty_delivered') is not None:
#                 self._sql('UPDATE sale_order_line SET qty_delivered=%s WHERE id=%s', (l['qty_delivered'], ll.id))
#         if so.get('invoice_status'):
#             self._sql('UPDATE sale_order SET invoice_status=%s WHERE id=%s', (so['invoice_status'], order.id))

#     # ------------------------------------------------------- delivery orders
#     def _picking_type(self, code, warehouse):
#         PT = self.env['stock.picking.type']
#         dom = [('company_id', '=', self.company.id), ('code', '=', code)]
#         pt = PT.search(dom + [('warehouse_id', '=', warehouse.id)], limit=1) if warehouse else PT.browse()
#         pt = pt or PT.search(dom, limit=1)
#         if not pt:
#             raise UserError(_('No %s operation type in Odoo 20.', code))
#         return pt

#     def _reference_link(self, order):
#         """Odoo 19 used procurement.group, Odoo 20 uses stock.reference: detect which one exists and
#         which fields of stock.picking / stock.move point to it. Never blocks the delivery migration."""
#         gmodel = next((m for m in ('stock.reference', 'procurement.group') if m in self.env), None)
#         if not gmodel:
#             return {}, {}
#         G = self.env[gmodel]
#         try:
#             with self.env.cr.savepoint():
#                 grp = G.browse()
#                 if 'sale_id' in G._fields:
#                     grp = G.search([('sale_id', '=', order.id)], limit=1)
#                 elif 'name' in G._fields:
#                     grp = G.search([('name', '=', order.name)], limit=1)
#                 if not grp:
#                     vals = {'name': order.name, 'sale_id': order.id,
#                             'partner_id': order.partner_shipping_id.id}
#                     grp = G.create({k: v for k, v in vals.items() if k in G._fields})

#                 def link(model):
#                     out = {}
#                     for fname, f in self.env[model]._fields.items():
#                         if getattr(f, 'comodel_name', None) == gmodel and f.type in ('many2one', 'many2many') \
#                                 and not f.compute and f.store:
#                             out[fname] = grp.id if f.type == 'many2one' else [(4, grp.id)]
#                             break
#                     return out
#                 return link('stock.picking'), link('stock.move')
#         except Exception as exc:  # noqa
#             self._warn(_('Could not link deliveries to the sale order reference (%(m)s): %(e)s', m=gmodel, e=exc))
#             return {}, {}

#     def _pickings(self, so, order, line_map):
#         rc = self.rc
#         ids = rc.search('stock.picking', [('origin', '=', so['name']), ('company_id', '=', self.rcid)])
#         if not ids:
#             return
#         Picking = self.env['stock.picking']
#         group_vals_pick, group_vals_move = self._reference_link(order)
#         mv_f = self.lf('stock.picking', 'move_ids', 'move_ids_without_package')
#         uom_f = self.lf('stock.move', 'product_uom', 'product_uom_id')
#         for p in rc.read('stock.picking', ids, PICK_READ):
#             hit = self._mapped('stock.picking', p['id'])
#             if hit:
#                 self._docs.append(('stock.picking', p['id'], hit))
#                 continue
#             dup = Picking.search([('name', '=', p['name']), ('company_id', '=', self.company.id)], limit=1)
#             if dup:
#                 self._link('stock.picking', p['id'], dup)
#                 self._docs.append(('stock.picking', p['id'], dup))
#                 self._note(_('Delivery %s already exists, linked', p['name']))
#                 continue
#             ptype = self._picking_type(p.get('picking_type_code') or 'outgoing', order.warehouse_id)
#             rmoves = rc.read('stock.move', rids(p.get('move_ids') or p.get('move_ids_without_package')), MOVE_READ)
#             mvals = []
#             for m in rmoves:
#                 prod = self.product(rid(m.get('product_id')), create=True)
#                 ll = line_map.get(rid(m.get('sale_line_id')))
#                 mv = {'name': m.get('description_picking') or m.get('name') or prod.display_name,
#                       'product_id': prod.id, 'product_uom_qty': m.get('product_uom_qty') or 0.0,
#                       uom_f: self.uom(rid(m['product_uom'])).id if rid(m.get('product_uom')) else prod.uom_id.id,
#                       'location_id': ptype.default_location_src_id.id,
#                       'location_dest_id': ptype.default_location_dest_id.id,
#                       'company_id': self.company.id}
#                 if ll:
#                     mv['sale_line_id'] = ll.id
#                 mv.update(group_vals_move)
#                 mv = {k: v for k, v in mv.items() if k in self.env['stock.move']._fields}
#                 mvals.append(mv)
#             vals = {'name': p['name'], 'picking_type_id': ptype.id, 'origin': order.name,
#                     'partner_id': self.partner(rid(p.get('partner_id')), create=True).id or order.partner_shipping_id.id,
#                     'location_id': ptype.default_location_src_id.id,
#                     'location_dest_id': ptype.default_location_dest_id.id,
#                     'scheduled_date': p.get('scheduled_date'), 'company_id': self.company.id,
#                     mv_f: [(0, 0, mv) for mv in mvals]}
#             vals.update(group_vals_pick)
#             vals = {k: v for k, v in vals.items() if k in Picking._fields}
#             picking = Picking.create(vals)
#             # Historical document: set states directly, NO stock move lines / quants are created.
#             for rm, lm in zip(rmoves, picking[mv_f].sorted('id')):
#                 done = rm.get('state') == 'done'
#                 self._sql('UPDATE stock_move SET state=%s, quantity=%s, picked=%s, date=COALESCE(%s, date) WHERE id=%s',
#                           (rm.get('state') or 'draft', (rm.get('quantity') or 0.0) if done else 0.0, done,
#                            rm.get('date') or None, lm.id))
#             self._sql('UPDATE stock_picking SET state=%s, date_done=%s, date_deadline=%s WHERE id=%s',
#                       (p.get('state') or 'draft', p.get('date_done') or None, p.get('date_deadline') or None, picking.id))
#             self._link('stock.picking', p['id'], picking)
#             self._docs.append(('stock.picking', p['id'], picking))
#             self.created += 1
#             self._note(_('Delivery created %(n)s (state %(s)s, no stock impact)', n=picking.name, s=p.get('state')))

#     # --------------------------------------------------------------- invoices
#     def _invoices(self, so, order, line_map):
#         rc = self.rc
#         inv_ids = rids(so.get('invoice_ids'))
#         if not inv_ids:
#             return
#         Move = self.env['account.move']
#         for m in sorted(rc.read('account.move', inv_ids, INV_READ + self._extra_names('invoice')),
#                         key=lambda x: x['id']):
#             if m.get('move_type') not in ('out_invoice', 'out_refund'):
#                 continue
#             move = self._mapped('account.move', m['id'])
#             if move:
#                 self._docs.append(('account.move', m['id'], move))
#                 with self.env.cr.savepoint():
#                     self._payments(m, move)
#                 continue
#             if m.get('state') == 'posted' and m.get('name'):
#                 dup = Move.search([('name', '=', m['name']), ('company_id', '=', self.company.id),
#                                    ('move_type', '=', m['move_type'])], limit=1)
#                 if dup:
#                     self._link('account.move', m['id'], dup)
#                     self._docs.append(('account.move', m['id'], dup))
#                     self._note(_('Invoice %s already exists, linked', m['name']))
#                     continue
#             move = self._create_invoice(m, line_map)
#             self._docs.append(('account.move', m['id'], move))
#             try:
#                 with self.env.cr.savepoint():
#                     self._payments(m, move)
#             except Exception as exc:  # noqa
#                 self._warn(_('Payments of %(n)s not migrated: %(e)s', n=move.name, e=exc))

#     def _create_invoice(self, m, line_map):
#         rc = self.rc
#         partner = self.partner(rid(m.get('partner_id')), create=True)
#         lines = sorted(rc.read('account.move.line', rids(m.get('invoice_line_ids')), AML_READ),
#                        key=lambda l: (l.get('sequence') or 0, l['id']))
#         tax_f = self.lf('account.move.line', 'tax_ids', 'tax_id')
#         lvals = []
#         for l in lines:
#             lv = {'sequence': l.get('sequence') or 10, 'name': l.get('name') or '/',
#                   'display_type': l.get('display_type') or 'product'}
#             if lv['display_type'] == 'product':
#                 prod = self.product(rid(l.get('product_id')), create=True)
#                 if prod:
#                     lv['product_id'] = prod.id
#                 lv.update(quantity=l.get('quantity') or 0.0, price_unit=l.get('price_unit') or 0.0,
#                           discount=l.get('discount') or 0.0)
#                 lv[tax_f] = [(6, 0, self.taxes(l.get('tax_ids')))]
#                 if rid(l.get('product_uom_id')):
#                     lv['product_uom_id'] = self.uom(rid(l['product_uom_id'])).id
#                 acc = self.account(rid(l.get('account_id')))
#                 if acc:
#                     lv['account_id'] = acc.id
#                 sols = [line_map[i].id for i in rids(l.get('sale_line_ids')) if line_map.get(i)]
#                 if sols:
#                     lv['sale_line_ids'] = [(6, 0, sols)]
#             lvals.append((0, 0, lv))
#         vals = {
#             'move_type': m['move_type'], 'partner_id': partner.id, 'company_id': self.company.id,
#             'invoice_date': m.get('invoice_date') or False, 'date': m.get('date') or m.get('invoice_date'),
#             'ref': m.get('ref') or False, 'payment_reference': m.get('payment_reference') or False,
#             'invoice_origin': m.get('invoice_origin') or False, 'narration': m.get('narration') or False,
#             'journal_id': self.journal(rid(m['journal_id'])).id,
#             'invoice_line_ids': lvals,
#         }
#         if rid(m.get('currency_id')):
#             vals['currency_id'] = self.currency(rid(m['currency_id'])).id
#         if rid(m.get('invoice_payment_term_id')):
#             vals['invoice_payment_term_id'] = self.payment_term(rid(m['invoice_payment_term_id'])).id
#         else:
#             vals['invoice_date_due'] = m.get('invoice_date_due') or False
#         if rid(m.get('invoice_user_id')):
#             vals['invoice_user_id'] = self.user(rid(m['invoice_user_id'])).id
#         vals.update(self._extra_vals('account.move', m, self.cfg.extra_invoice_fields))
#         if 'job_number_id' in self.env['account.move']._fields:
#             job = self.job_number(m.get('x_studio_job_number'))
#             if job:
#                 vals['job_number_id'] = job.id
#             elif m.get('state') == 'posted':
#                 self._note(_('Missing source Job Number on invoice %s; keeping draft.', m.get('name')))
#         else:
#             raise UserError(_('Destination field job_number_id is missing.'))
#         move = self.env['account.move'].create(vals)

#         # Force the original name as early as possible (before posting)
#         source_name = m.get('name')
#         if source_name and source_name != '/':
#             # Check if this exact name already exists
#             existing = self.env['account.move'].search([
#                 ('name', '=', source_name),
#                 ('company_id', '=', self.company.id),
#                 ('move_type', '=', m['move_type']),
#             ], limit=1)
#             if existing and existing.id != move.id:
#                 # Name already taken → leave draft and warn
#                 self._warn(_('Invoice name %s already exists. Left as draft.', source_name))
#                 self._link('account.move', m['id'], move)
#                 self.created += 1
#                 self._note(_('Invoice created as draft (name conflict): %s', move.name))
#                 return move

#             # Force the name via SQL while still in draft
#             self._sql('UPDATE account_move SET name=%s WHERE id=%s', (source_name, move.id))
#             move.invalidate_recordset(['name'])

#         state = m.get('state')
#         if state == 'posted' and move.job_number_id:
#             try:
#                 move.action_post()
#             except Exception as e:
#                 self._warn(_('Could not post invoice %s: %s. Left as draft.', source_name or move.name, e))
#         elif state == 'cancel':
#             move.button_cancel()

#         self._link('account.move', m['id'], move)
#         self.created += 1
#         self._note(_('Invoice created %(n)s (state %(s)s)', n=move.name, s=move.state))
#         if abs((m.get('amount_total') or 0) - move.amount_total) > 0.05:
#             self._warn(_('Invoice %(n)s total differs: Odoo 19 %(a)s vs Odoo 20 %(b)s',
#                          n=move.name, a=m.get('amount_total'), b=move.amount_total))
#         return move
#     # --------------------------------------------------------------- payments
#     def _payments(self, rmove, move):
#         if move.state != 'posted' or move.payment_state in ('paid', 'in_payment', 'reversed'):
#             return
#         if rmove.get('payment_state') not in ('paid', 'in_payment', 'partial'):
#             return
#         rc = self.rc
#         rec_ids = rc.search('account.partial.reconcile', [
#             '|', ('debit_move_id.move_id', '=', rmove['id']), ('credit_move_id.move_id', '=', rmove['id'])])
#         if not rec_ids:
#             return
#         recs = rc.read('account.partial.reconcile', rec_ids, ['debit_move_id', 'credit_move_id'])
#         line_ids = {rid(r['debit_move_id']) for r in recs} | {rid(r['credit_move_id']) for r in recs}
#         counter = [l for l in rc.read('account.move.line', list(line_ids), ['move_id', 'payment_id'])
#                    if rid(l.get('move_id')) != rmove['id']]
#         pay_ids = sorted({rid(l.get('payment_id')) for l in counter if rid(l.get('payment_id'))})
#         if len(pay_ids) < len({rid(l.get('move_id')) for l in counter}):
#             self._warn(_('Invoice %s is also reconciled with non-payment entries (e.g. credit notes); those links were not migrated.', move.name))
#         Pay = self.env['account.payment']
#         for pid in pay_ids:
#             pay = self._mapped('account.payment', pid)
#             if not pay:
#                 p = rc.read_one('account.payment', pid, PAY_READ)
#                 if p.get('state') in ('draft', 'canceled', 'cancel', 'rejected'):
#                     continue
#                 memo_f = self.lf('account.payment', 'memo', 'ref')
#                 pvals = {
#                     'payment_type': p['payment_type'], 'partner_type': p['partner_type'],
#                     'partner_id': self.partner(rid(p.get('partner_id')), create=True).id or move.partner_id.id,
#                     'amount': p['amount'], 'date': p['date'], 'company_id': self.company.id,
#                     'journal_id': self.journal(rid(p['journal_id'])).id,
#                     memo_f: '%s [%s]' % (p.get('memo') or p.get('ref') or '', p['name']),
#                 }
#                 if rid(p.get('currency_id')):
#                     pvals['currency_id'] = self.currency(rid(p['currency_id'])).id
#                 pay = Pay.create(pvals)
#                 pay.action_post()
#                 self._link('account.payment', pid, pay)
#                 self.created += 1
#                 self._note(_('Payment created %(n)s for %(a)s', n=pay.name, a=p['amount']))
#             recv = (move.line_ids + pay.move_id.line_ids).filtered(
#                 lambda l: l.account_id.account_type in ('asset_receivable', 'liability_payable')
#                 and not l.reconciled and l.parent_state == 'posted')
#             if len(recv.mapped('move_id')) == 2:
#                 recv.reconcile()
#                 self._note(_('Reconciled %(i)s with %(p)s', i=move.name, p=pay.name))

#     # ======================================================================
#     # PURCHASE: order + lines -> receipts / returns -> bills / refunds -> payments -> attachments
#     # ======================================================================
#     # No e-mails, followers or tracking messages while importing history.
#     _PO_CONTEXT = {'tracking_disable': True, 'mail_create_nolog': True, 'mail_create_nosubscribe': True,
#                    'mail_auto_subscribe_no_notify': True, 'mail_notrack': True, 'skip_intercompany_sync': True}

#     def _po_env(self, model):
#         return self.env[model].with_company(self.company).with_context(**self._PO_CONTEXT)

#     def _po_step(self, label, fn, *args):
#         """Run one step in a savepoint. On failure the step is rolled back and reported, the rest goes on."""
#         memo, docs, created = dict(self.memo), list(self._docs), self.created
#         try:
#             with self.env.cr.savepoint():
#                 return fn(*args)
#         except Exception as exc:  # noqa
#             # records created inside the step are gone: do not keep them in the caches
#             self.memo, self._docs, self.created = memo, docs, created
#             self._warn(_('%(l)s not fully migrated: %(e)s', l=label, e=exc))
#             return None

#     def _one_purchase(self, remote_id):
#         rc = self.rc
#         po = rc.read_one('purchase.order', remote_id, PO_READ)
#         self.last_name = po.get('name')
#         PO = self._po_env('purchase.order').with_context(active_test=False)
#         rlines = sorted(rc.read('purchase.order.line', rids(po.get('order_line')), POL_READ),
#                         key=lambda l: (l.get('sequence') or 0, l['id']))
#         order = self._mapped('purchase.order', remote_id)
#         new_order = False
#         if not order:
#             dup = PO.search([('name', '=', po['name']), ('company_id', '=', self.company.id)], limit=1)
#             if dup:
#                 return 'skipped', dup, _('A purchase order with this number already exists in Odoo 20 (not migrated by this tool); left untouched.')
#             order = self._create_purchase(po, rlines)
#             new_order = True
#         order = order.with_company(self.company).with_context(**self._PO_CONTEXT)
#         line_map = {l['id']: self._mapped('purchase.order.line', l['id']) for l in rlines}
#         if abs((po.get('amount_total') or 0) - order.amount_total) > 0.05:
#             self._warn(_('Total differs: Odoo 19 %(a)s vs Odoo 20 %(b)s', a=po.get('amount_total'), b=order.amount_total))

#         self._docs = [('purchase.order', po['id'], order)]
#         self._po_step(_('receipts'), self._po_receipts, po, order, line_map)
#         self._po_step(_('vendor bills'), self._po_bills, po, order, line_map)
#         if self.cfg.copy_attachments:
#             for rmodel, rec_id, rec in list(self._docs):
#                 self._po_step(_('attachments of %s', rec.display_name), self._po_attachments, rmodel, rec_id, rec)
#                 if rmodel == 'account.move':
#                     self._po_step(_('bill preview of %s', rec.display_name), self._po_main_attachment, rec_id, rec)
#         if new_order or self.created:      # a plain re-run must not undo receipts made later in Odoo 20
#             self._po_step(_('purchase statuses'), self._sync_purchase_status, po, order, rlines, line_map)
#         status = 'warning' if self.warnings else ('success' if (new_order or self.created) else 'skipped')
#         return status, order, '; '.join(self.notes) or _('Already migrated')

#     # -------------------------------------------------- purchase order + lines
#     def _po_tax_mode(self, model, lines, qty_field):
#         """Odoo 20 only: tell whether the unit prices include tax, worked out from the Odoo 19 line amounts."""
#         if 'document_tax_mode' not in self.env[model]._fields:
#             return {}
#         for l in lines:
#             sub, tot = l.get('price_subtotal') or 0.0, l.get('price_total') or 0.0
#             if abs(tot - sub) < 0.02:
#                 continue
#             gross = (l.get(qty_field) or 0.0) * (l.get('price_unit') or 0.0) * (1 - (l.get('discount') or 0.0) / 100)
#             return {'document_tax_mode': 'tax_included' if abs(gross - tot) < abs(gross - sub) else 'tax_excluded'}
#         return {}

#     def _po_picking_type(self, remote_type_id, code=None):
#         """Same operation (receipt / dropship / delivery) in the matching warehouse."""
#         wh = False
#         if remote_type_id:
#             d = self._memo(('po_ptype', remote_type_id), lambda: self.rc.read_one(
#                 'stock.picking.type', remote_type_id, ['code', 'warehouse_id']))
#             code, wh = d.get('code') or code, rid(d.get('warehouse_id'))
#         return self._picking_type(code or 'incoming', self.warehouse(wh))

#     def _po_user(self, remote_id):
#         """Buyer; documents made automatically by OdooBot get no buyer (that user cannot be activated)."""
#         login = self._memo(('po_login', remote_id), lambda: self.rc.read_one('res.users', remote_id, ['login'])['login'])
#         return False if login == '__system__' else self.user(remote_id).id

#     def _po_job(self, model, value):
#         """Job number of a purchase order / bill. Creates a missing one itself: job_number() filters the
#         analytic plans by company_id, a field account.analytic.plan does not have in Odoo 20."""
#         value = str(value or '').strip()
#         if not value or 'job_number_id' not in self.env[model]._fields:
#             return {}
#         Account = self.env['account.analytic.account'].with_context(active_test=False)
#         if ('job_number', value) not in self.memo and not Account.search_count(
#                 [('name', '=', value), ('company_id', '=', self.company.id)]):
#             plan = self.env['account.analytic.plan'].search([], limit=1)
#             if not plan:
#                 raise UserError(_('Create an analytic plan in Odoo 20 first (needed for job number %s).', value))
#             self.memo[('job_number', value)] = Account.create(
#                 {'name': value, 'company_id': self.company.id, 'plan_id': plan.id})
#             self._note(_('Job Number created: %s', value))
#         return {'job_number_id': self.job_number(value).id}

#     def _pol_vals(self, l, confirmed):
#         L = self.env['purchase.order.line']._fields
#         vals = {'sequence': l.get('sequence') or 10, 'name': l.get('name') or '/',
#                 'display_type': l.get('display_type') or False}
#         if vals['display_type']:
#             vals['product_qty'] = 0.0
#             return vals
#         prod = self.product(rid(l.get('product_id')), create=self.cfg.create_missing)
#         if prod:
#             vals['product_id'] = prod.id
#         vals.update(product_qty=l.get('product_qty') or 0.0, price_unit=l.get('price_unit') or 0.0,
#                     discount=l.get('discount') or 0.0)
#         if l.get('date_planned'):
#             vals['date_planned'] = l['date_planned']
#             if confirmed and 'date_promised' in L:
#                 vals['date_promised'] = l['date_planned']
#         if 'is_downpayment' in L:
#             vals['is_downpayment'] = bool(l.get('is_downpayment'))
#         vals[self.lf('purchase.order.line', 'tax_ids', 'taxes_id')] = [
#             (6, 0, self.taxes(l.get('tax_ids') or l.get('taxes_id')))]
#         # Odoo 19: product_uom_id, Odoo 20: uom_id
#         ruom = rid(l.get('uom_id') or l.get('product_uom_id') or l.get('product_uom'))
#         if ruom:
#             vals[self.lf('purchase.order.line', 'uom_id', 'product_uom_id', 'product_uom')] = self.uom(ruom).id
#         return vals

#     def _create_purchase(self, po, rlines):
#         PO = self._po_env('purchase.order')
#         state = po.get('state') or 'draft'
#         locked = bool(po.get('locked'))
#         if state == 'done':     # databases coming from older versions
#             state, locked = 'purchase', True
#         confirmed = state == 'purchase'
#         partner = self.partner(rid(po['partner_id']), create=self.cfg.create_missing)
#         vals = {
#             'name': po['name'], 'company_id': self.company.id, 'partner_id': partner.id,
#             'date_order': po.get('date_order'), 'origin': po.get('origin') or False,
#             'partner_ref': po.get('partner_ref') or False, 'note': po.get('note') or False,
#             'priority': po.get('priority') or '0', 'acknowledged': bool(po.get('acknowledged')),
#         }
#         if rid(po.get('dest_address_id')):
#             vals['dest_address_id'] = self.partner(rid(po['dest_address_id']), create=True).id
#         if rid(po.get('user_id')):
#             vals['user_id'] = self._po_user(rid(po['user_id']))
#         if rid(po.get('payment_term_id')):
#             vals['payment_term_id'] = self.payment_term(rid(po['payment_term_id'])).id
#         if rid(po.get('currency_id')):
#             vals['currency_id'] = self.currency(rid(po['currency_id'])).id
#         if 'picking_type_id' in PO._fields:
#             vals['picking_type_id'] = self._po_picking_type(rid(po.get('picking_type_id'))).id
#         vals.update(self._po_tax_mode('purchase.order', rlines, 'product_qty'))
#         vals.update(self._po_job('purchase.order', po.get('x_studio_job_number')))
#         vals = {k: v for k, v in vals.items() if k in PO._fields}
#         vals['order_line'] = [(0, 0, self._pol_vals(l, confirmed)) for l in rlines]
#         order = PO.create(vals)

#         for rl, ll in zip(rlines, order.order_line.sorted('id')):
#             self._link('purchase.order.line', rl['id'], ll)
#             if not rl.get('display_type'):
#                 self._fix_po_line(rl, ll)
#         self._link('purchase.order', po['id'], order)

#         # Original state WITHOUT button_confirm(): no automatic receipt, no e-mail to the vendor.
#         write = {'state': state, 'date_approve': po.get('date_approve') or False}
#         if 'locked' in order._fields:
#             write['locked'] = locked
#         order.sudo().write(write)
#         self.created += 1
#         self._note(_('Purchase order created %(n)s (state %(s)s)', n=order.name, s=order.state))
#         return order

#     def _fix_po_line(self, rl, ll):
#         """Odoo may replace price / discount / taxes from the vendor pricelist: put the Odoo 19 values back."""
#         fix = {}
#         for f in ('product_qty', 'price_unit', 'discount'):
#             if float_compare(ll[f], rl.get(f) or 0.0, precision_digits=6) != 0:
#                 fix[f] = rl.get(f) or 0.0
#         tax_f = self.lf('purchase.order.line', 'tax_ids', 'taxes_id')
#         want = self.taxes(rl.get('tax_ids') or rl.get('taxes_id'))
#         if set(want) != set(ll[tax_f].ids):
#             fix[tax_f] = [(6, 0, want)]
#         if fix:
#             ll.write(fix)

#     # ------------------------------------------------------ receipts / returns
#     def _po_location(self, remote_id, fallback):
#         """Vendor / customer locations by usage, internal ones by full name, otherwise the operation default."""
#         if not remote_id:
#             return fallback

#         def f():
#             d = self.rc.read_one('stock.location', remote_id, ['usage', 'complete_name'])
#             Loc = self.env['stock.location']
#             dom = [('company_id', 'in', [False, self.company.id]), ('usage', '=', d.get('usage'))]
#             loc = Loc.search(dom + [('complete_name', '=', d.get('complete_name'))], limit=1)
#             if not loc and d.get('usage') in ('supplier', 'customer'):
#                 loc = Loc.search(dom, limit=1)
#             return loc
#         return self._memo(('po_location', remote_id), f) or fallback

#     def _po_reference(self, order):
#         """Odoo 20 groups the documents of one order with stock.reference."""
#         if 'reference_ids' not in order._fields or 'reference_ids' not in self.env['stock.move']._fields:
#             return {}
#         if not order.reference_ids:
#             order.reference_ids = [(0, 0, {'name': order.name})]
#         return {'reference_ids': [(6, 0, order.reference_ids.ids)]}

#     def _po_link_moves(self, rmoves, line_map):
#         """A receipt shared by several orders: attach its moves to the lines of the current order."""
#         for rm in rmoves:
#             lm = self._mapped('stock.move', rm['id'])
#             ll = line_map.get(rid(rm.get('purchase_line_id')))
#             if lm and ll and not lm.purchase_line_id:
#                 lm.with_context(**self._PO_CONTEXT).write({'purchase_line_id': ll.id})
#                 self.created += 1

#     def _po_receipts(self, po, order, line_map):
#         rc = self.rc
#         if 'purchase_line_id' not in self.env['stock.move']._fields:
#             raise UserError(_('Install purchase_stock in Odoo 20 to migrate receipts.'))
#         # picking_ids also holds backorders and returns, which do not have the order number as origin
#         ids = rids(po.get('picking_ids')) or rc.search(
#             'stock.picking', [('origin', '=', po['name']), ('company_id', '=', self.rcid)])
#         if not ids:
#             return
#         reference = self._po_reference(order)
#         for p in sorted(rc.read('stock.picking', ids, PO_PICK_READ), key=lambda x: x['id']):
#             rmoves = sorted(rc.read('stock.move', rids(p.get('move_ids') or p.get('move_ids_without_package')),
#                                     PO_MOVE_READ), key=lambda x: x['id'])
#             picking = self._mapped('stock.picking', p['id'])
#             if picking:
#                 self._po_link_moves(rmoves, line_map)
#             else:
#                 picking = self._create_receipt(p, rmoves, order, line_map, reference)
#             self._docs.append(('stock.picking', p['id'], picking))

#     def _create_receipt(self, p, rmoves, order, line_map, reference):
#         Picking, Move = self._po_env('stock.picking'), self.env['stock.move']
#         ptype = self._po_picking_type(rid(p.get('picking_type_id')), p.get('picking_type_code'))
#         src = self._po_location(rid(p.get('location_id')), ptype.default_location_src_id)
#         dest = self._po_location(rid(p.get('location_dest_id')), ptype.default_location_dest_id)
#         uom_f = self.lf('stock.move', 'uom_id', 'product_uom', 'product_uom_id')   # Odoo 20: uom_id
#         mvals = []
#         for m in rmoves:
#             prod = self.product(rid(m.get('product_id')), create=True)
#             ruom = rid(m.get('uom_id') or m.get('product_uom'))
#             ll = line_map.get(rid(m.get('purchase_line_id')))
#             origin_move = self._mapped('stock.move', rid(m['origin_returned_move_id'])) \
#                 if rid(m.get('origin_returned_move_id')) else None
#             mv = {'name': m.get('description_picking') or m.get('name') or prod.display_name,
#                   'description_picking': m.get('description_picking') or False,
#                   'product_id': prod.id, 'product_uom_qty': m.get('product_uom_qty') or 0.0,
#                   uom_f: self.uom(ruom).id if ruom else prod.uom_id.id,
#                   'location_id': src.id, 'location_dest_id': dest.id, 'company_id': self.company.id,
#                   'origin': order.name, 'to_refund': bool(m.get('to_refund')),
#                   'purchase_line_id': ll.id if ll else False,
#                   'origin_returned_move_id': origin_move.id if origin_move else False}
#             if m.get('date'):
#                 mv['date'] = m['date']
#             mv.update(reference)
#             mvals.append((0, 0, {k: v for k, v in mv.items() if k in Move._fields}))

#         name = p['name']
#         if Picking.with_context(active_test=False).search_count(
#                 [('name', '=', name), ('company_id', '=', self.company.id)]):
#             # Transfer numbers are unique per company, and this one belongs to another Odoo 20 transfer.
#             name = '%s-V19-%s' % (name, p['id'])
#             self._note(_('Transfer number %(a)s is already used in Odoo 20, imported as %(b)s', a=p['name'], b=name))
#         partner = self.partner(rid(p.get('partner_id')), create=True) or order.partner_id
#         vals = {'name': name, 'picking_type_id': ptype.id, 'origin': p.get('origin') or order.name,
#                 'partner_id': partner.id, 'location_id': src.id, 'location_dest_id': dest.id,
#                 'scheduled_date': p.get('scheduled_date'), 'company_id': self.company.id, 'move_ids': mvals}
#         for f in ('return_id', 'backorder_id'):
#             linked = self._mapped('stock.picking', rid(p[f])) if rid(p.get(f)) else None
#             if linked:
#                 vals[f] = linked.id
#         picking = Picking.create({k: v for k, v in vals.items() if k in Picking._fields})
#         moves = picking.move_ids.sorted('id')
#         for rm, lm in zip(rmoves, moves):
#             self._link('stock.move', rm['id'], lm)

#         state = p.get('state') or 'draft'
#         if state in ('done', 'cancel'):
#             # Historical document: states are set directly, NO stock move lines / quants / valuation are created.
#             for rm, lm in zip(rmoves, moves):
#                 done = rm.get('state') == 'done'
#                 self._sql('UPDATE stock_move SET state=%s, quantity=%s, picked=%s, date=COALESCE(%s, date) WHERE id=%s',
#                           (rm.get('state') or state, (rm.get('quantity') or 0.0) if done else 0.0, done,
#                            rm.get('date') or None, lm.id))
#             self._sql('UPDATE stock_picking SET state=%s, date_done=%s, date_deadline=%s WHERE id=%s',
#                       (state, p.get('date_done') or None, p.get('date_deadline') or None, picking.id))
#             self._note(_('Receipt created %(n)s (state %(s)s, no stock impact)', n=picking.name, s=state))
#         elif state == 'draft':
#             self._note(_('Receipt created %(n)s (state draft)', n=picking.name))
#         else:
#             # Still open in Odoo 19: confirm it for real so that it can be received in Odoo 20.
#             moves._action_confirm(merge=False)
#             moves._action_assign()
#             self._note(_('Open receipt created %(n)s (state %(s)s, to be validated in Odoo 20)',
#                          n=picking.name, s=picking.state))
#         self._link('stock.picking', p['id'], picking)
#         self.created += 1
#         return picking

#     # --------------------------------------------------- vendor bills / refunds
#     def _po_bills(self, po, order, line_map):
#         rc = self.rc
#         ids = rids(po.get('invoice_ids'))
#         if not ids:
#             return
#         bills = []
#         for m in sorted(rc.read('account.move', ids, BILL_READ + self._extra_names('invoice')), key=lambda x: x['id']):
#             if m.get('move_type') not in ('in_invoice', 'in_refund'):
#                 continue
#             rlines = sorted(rc.read('account.move.line', rids(m.get('invoice_line_ids')), BILL_LINE_READ),
#                             key=lambda l: (l.get('sequence') or 0, l['id']))
#             move = self._mapped('account.move', m['id'])
#             if move:
#                 self._po_link_bill_lines(rlines, line_map)
#                 self._po_step(_('accounts of bill %s', move.name or m['id']), self._fix_bill_accounts, rlines, move)
#                 # Posting failed in an earlier run: try again now that the cause may be fixed.
#                 # Drafts kept on purpose (possible duplicates) do not carry the Odoo 19 number.
#                 if m.get('state') == 'posted' and move.state == 'draft' and not move.posted_before \
#                         and move.name and move.name == m.get('name'):
#                     move = move.with_company(self.company).with_context(**self._PO_CONTEXT)
#                     if self._post_bill(move, m['name']):
#                         self.created += 1
#                         self._note(_('Bill %s posted', move.name))
#             else:
#                 move = self._po_step(_('Bill %s', m.get('name') or m.get('ref') or m['id']),
#                                      self._create_bill, m, rlines, line_map)
#             if move:
#                 bills.append((m, move))
#                 self._docs.append(('account.move', m['id'], move))
#         # Payments only once every bill AND refund exists: they can be reconciled with each other.
#         for m, move in bills:
#             self._po_step(_('Payments of %s', move.name or m.get('name')), self._bill_payments, m, move)

#     def _po_account(self, remote_id):
#         """Odoo 20 account by code, otherwise by exact name and type when exactly one matches: some charts
#         (India) no longer have codes in Odoo 20, so 210700 Purchase Expense is just "Purchase Expense"."""
#         def f():
#             d = self.rc.read_one('account.account', remote_id, ['code', 'name', 'account_type'])
#             Account = self.env['account.account'].with_company(self.company)
#             dom = [('company_ids', 'parent_of', self.company.id)]
#             acc = Account.search(dom + [('code', '=', d['code'])], limit=1) if d.get('code') else Account
#             if not acc:
#                 same = Account.search(dom + [('name', '=ilike', self._esc_like(d['name'])),
#                                              ('account_type', '=', d['account_type'])], limit=2)
#                 if len(same) == 1:
#                     acc = same
#                     self._note(_('Account %(a)s matched by name: %(b)s',
#                                  a='%s %s' % (d.get('code') or '', d['name']), b=acc.display_name))
#             return acc
#         return self._memo(('po_account', remote_id), f)

#     def _fix_bill_accounts(self, rlines, move):
#         """Re-run: put the right account on lines that got the default one because the account was missing.
#         A line whose account was changed by hand to something else is left alone."""
#         for rl in rlines:
#             aml = self._mapped('account.move.line', rl['id'])
#             if not aml or not rid(rl.get('account_id')) or aml.display_type != 'product':
#                 continue
#             acc = self._po_account(rid(rl['account_id']))
#             aml = aml.with_company(self.company).with_context(**self._PO_CONTEXT)
#             if not acc or aml.account_id == acc:
#                 continue
#             default = move.journal_id.default_account_id
#             if aml.product_id:
#                 accounts = aml.product_id.product_tmpl_id.with_company(self.company).get_product_accounts(
#                     fiscal_pos=move.fiscal_position_id)
#                 for key in ('expense', 'stock_valuation'):
#                     default |= accounts.get(key) or default.browse()
#             if aml.account_id not in default:
#                 continue
#             old = aml.account_id.display_name
#             aml.write({'account_id': acc.id})
#             self.created += 1
#             self._note(_('Bill %(n)s: account changed from %(a)s to %(b)s', n=move.name or move.id, a=old, b=acc.display_name))

#     def _po_link_bill_lines(self, rlines, line_map):
#         """A bill covering several orders: attach its lines to the order being migrated now."""
#         for rl in rlines:
#             ll = line_map.get(rid(rl.get('purchase_line_id')))
#             aml = self._mapped('account.move.line', rl['id'])
#             if ll and aml and not aml.purchase_line_id:
#                 aml.with_context(**self._PO_CONTEXT).write({'purchase_line_id': ll.id})
#                 self.created += 1

#     def _post_bill(self, move, source_name):
#         try:
#             with self.env.cr.savepoint():
#                 move.action_post()
#         except Exception as exc:  # noqa
#             self._warn(_('Could not post bill %(n)s: %(e)s. Left as draft.', n=source_name or move.id, e=exc))
#             return False
#         if source_name and move.name != source_name:
#             self._warn(_('Bill %(a)s was numbered %(b)s by Odoo 20.', a=source_name, b=move.name))
#         return move.state == 'posted'

#     def _create_bill(self, m, rlines, line_map):
#         Move = self._po_env('account.move')
#         partner = self.partner(rid(m.get('partner_id')), create=True)
#         state, source_name = m.get('state'), m.get('name') if m.get('name') not in (False, None, '', '/') else False
#         keep_draft = False
#         if source_name:
#             same = Move.search([('name', '=', source_name), ('company_id', '=', self.company.id),
#                                 ('move_type', 'in', ('in_invoice', 'in_refund'))], limit=1)
#             migrated = same and self.Map.search_count([
#                 ('config_id', '=', self.cfg.id), ('local_model', '=', 'account.move'), ('local_id', '=', same.id)])
#             if same and not migrated and same.commercial_partner_id == partner.commercial_partner_id:
#                 if same.move_type == m['move_type'] and abs(same.amount_total - (m.get('amount_total') or 0)) <= 0.05:
#                     self._link('account.move', m['id'], same)
#                     self._note(_('Bill %s already exists, linked', source_name))
#                     return same
#                 keep_draft = True
#                 self._warn(_('Bill %s already exists for this vendor with another total. Left as draft, please check for a duplicate.', source_name))
#             elif same:
#                 self._warn(_('Bill number %s is already used by another bill in Odoo 20; this bill gets a new number.', source_name))
#             if same:
#                 source_name = False

#         lvals = []
#         for l in rlines:
#             lv = {'sequence': l.get('sequence') or 10, 'name': l.get('name') or '/',
#                   'display_type': l.get('display_type') or 'product'}
#             if lv['display_type'] == 'product':
#                 prod = self.product(rid(l.get('product_id')), create=True)
#                 if prod:
#                     lv['product_id'] = prod.id
#                 lv.update(quantity=l.get('quantity') or 0.0, price_unit=l.get('price_unit') or 0.0,
#                           discount=l.get('discount') or 0.0)
#                 lv['tax_ids'] = [(6, 0, self.taxes(l.get('tax_ids')))]
#                 if rid(l.get('product_uom_id')):
#                     lv['product_uom_id'] = self.uom(rid(l['product_uom_id'])).id
#                 if rid(l.get('account_id')):
#                     acc = self._po_account(rid(l['account_id']))
#                     if acc:
#                         lv['account_id'] = acc.id
#                     else:
#                         self._warn(_('Account "%s" not found in Odoo 20; the default account is used on the bill.',
#                                      l['account_id'][1] if isinstance(l['account_id'], (list, tuple)) else l['account_id']))
#                 ll = line_map.get(rid(l.get('purchase_line_id')))
#                 if ll:
#                     lv['purchase_line_id'] = ll.id
#             lvals.append((0, 0, lv))

#         vals = {
#             'move_type': m['move_type'], 'partner_id': partner.id, 'company_id': self.company.id,
#             'invoice_date': m.get('invoice_date') or False,
#             'date': m.get('date') or m.get('invoice_date') or False,
#             'ref': m.get('ref') or False, 'payment_reference': m.get('payment_reference') or False,
#             'invoice_origin': m.get('invoice_origin') or False, 'narration': m.get('narration') or False,
#             'journal_id': self.journal(rid(m['journal_id'])).id,
#             'invoice_line_ids': lvals,
#         }
#         currency = self.currency(rid(m['currency_id'])) if rid(m.get('currency_id')) else self.company.currency_id
#         vals['currency_id'] = currency.id
#         if currency != self.company.currency_id and m.get('invoice_currency_rate') and rid(m.get('company_currency_id')) \
#                 and self.currency(rid(m['company_currency_id'])) == self.company.currency_id:
#             vals['invoice_currency_rate'] = m['invoice_currency_rate']     # same ledger amounts as Odoo 19
#         if rid(m.get('invoice_payment_term_id')):
#             vals['invoice_payment_term_id'] = self.payment_term(rid(m['invoice_payment_term_id'])).id
#         else:
#             vals['invoice_date_due'] = m.get('invoice_date_due') or False
#         if rid(m.get('invoice_user_id')):
#             vals['invoice_user_id'] = self._po_user(rid(m['invoice_user_id']))
#         vals.update(self._po_tax_mode('account.move', rlines, 'quantity'))
#         vals.update(self._extra_vals('account.move', m, self.cfg.extra_invoice_fields))
#         # The job number is copied when there is one; a bill without it is still posted.
#         vals.update(self._po_job('account.move', m.get('x_studio_job_number')))
#         move = Move.create(vals)

#         for rl, ll in zip(rlines, move.invoice_line_ids.sorted('id')):
#             self._link('account.move.line', rl['id'], ll)
#         self._link('account.move', m['id'], move)
#         if source_name:
#             move.write({'name': source_name})

#         if state == 'posted' and not keep_draft:
#             self._post_bill(move, source_name)
#         elif state == 'cancel':
#             move.button_cancel()

#         self.created += 1
#         self._note(_('Bill created %(n)s (state %(s)s)', n=move.name or source_name or m.get('ref') or move.id, s=move.state))
#         if abs((m.get('amount_total') or 0) - move.amount_total) > 0.05:
#             self._warn(_('Bill %(n)s total differs: Odoo 19 %(a)s vs Odoo 20 %(b)s',
#                          n=move.name, a=m.get('amount_total'), b=move.amount_total))
#         return move

#     # ------------------------------------------------------------ bill payments
#     def _bill_payments(self, m, move):
#         """Recreate the payments of a bill / refund, reconcile them, and check the open balance."""
#         if m.get('state') != 'posted' or m.get('payment_state') in (False, None, 'not_paid'):
#             return
#         if move.state != 'posted':
#             self._warn(_('Bill %s is not posted in Odoo 20: its payments were not migrated.', m.get('name')))
#             return
#         rc = self.rc
#         pay_ids, refund_ids, others = set(rids(m.get('matched_payment_ids'))), set(), 0
#         rec_ids = rc.search('account.partial.reconcile', [
#             '|', ('debit_move_id.move_id', '=', m['id']), ('credit_move_id.move_id', '=', m['id'])])
#         if rec_ids:
#             recs = rc.read('account.partial.reconcile', rec_ids, ['debit_move_id', 'credit_move_id'])
#             line_ids = {rid(r['debit_move_id']) for r in recs} | {rid(r['credit_move_id']) for r in recs}
#             for l in rc.read('account.move.line', list(line_ids), ['move_id', 'payment_id']):
#                 counterpart = rid(l.get('move_id'))
#                 if counterpart == m['id']:
#                     continue
#                 if rid(l.get('payment_id')):
#                     pay_ids.add(rid(l['payment_id']))
#                 elif self._mapped('account.move', counterpart):
#                     refund_ids.add(counterpart)
#                 else:
#                     others += 1

#         # Paid by hand in Odoo 20 since the last run: creating the Odoo 19 payment too would pay the bill twice.
#         paid_by_hand = move.currency_id.is_zero(move.amount_residual) or any(
#             not self.Map.search_count([('config_id', '=', self.cfg.id), ('local_model', '=', 'account.payment'),
#                                        ('local_id', '=', pay.id)])
#             for pay in (move.reconciled_payment_ids if 'reconciled_payment_ids' in move._fields
#                         else move.matched_payment_ids))
#         for refund_id in sorted(refund_ids):
#             self._po_reconcile(move, self._mapped('account.move', refund_id))
#         pays = self.env['account.payment']
#         for pid in sorted(pay_ids):
#             if paid_by_hand and not self._mapped('account.payment', pid):
#                 self._warn(_('Bill %s already has a payment made in Odoo 20: the Odoo 19 payment was not created.', move.name))
#                 continue
#             pay = self._bill_payment(pid, m, move)
#             if not pay:
#                 continue
#             pays |= pay
#             self._docs.append(('account.payment', pid, pay))
#             if pay.move_id:
#                 self._po_reconcile(move, pay.move_id)
#             elif pay not in move.matched_payment_ids:
#                 move.write({'matched_payment_ids': [(4, pay.id)]})      # payment without journal entry

#         if others:
#             self._warn(_('Bill %(n)s: %(c)s settlement(s) made directly from a bank statement or journal entry were not migrated.',
#                          n=move.name, c=others))
#         if m.get('amount_residual') is not None and abs(abs(m['amount_residual']) - abs(move.amount_residual)) > 0.05:
#             self._warn(_('Bill %(n)s open balance differs: Odoo 19 %(a)s vs Odoo 20 %(b)s',
#                          n=move.name, a=m['amount_residual'], b=move.amount_residual))
#         elif m.get('payment_state') == 'paid' and move.payment_state == 'in_payment' \
#                 and move.currency_id.is_zero(move.amount_residual):
#             # Fully settled. Odoo 20 says "In Payment" only because the bank statement that matched the payment
#             # stays in Odoo 19: flag the payment as matched, the bill then becomes Paid like in Odoo 19.
#             for pay in pays:
#                 self._sql("UPDATE account_payment SET is_matched=true, state='reconciled' WHERE id=%s", (pay.id,))
#             for f in ('payment_state', 'status_in_payment'):
#                 if f in move._fields and move._fields[f].store:
#                     self.env.add_to_compute(move._fields[f], move)
#             self.env.flush_all()
#         self._note(_('Bill %(n)s payment status: %(s)s', n=move.name, s=move.payment_state))

#     def _bill_payment(self, pid, m, move):
#         pay = self._mapped('account.payment', pid)
#         if pay:
#             return pay
#         p = self.rc.read_one('account.payment', pid, BILL_PAY_READ)
#         if p.get('state') in ('draft', 'canceled', 'cancel', 'rejected'):
#             return None
#         Pay = self._po_env('account.payment')
#         vals = {
#             'payment_type': p['payment_type'], 'partner_type': p['partner_type'],
#             'partner_id': (self.partner(rid(p.get('partner_id')), create=True) or move.partner_id).id,
#             'amount': p['amount'], 'date': p['date'], 'company_id': self.company.id,
#             'journal_id': self.journal(rid(p['journal_id'])).id,
#             self.lf('account.payment', 'memo', 'ref'): '%s [%s]' % (p.get('memo') or p.get('ref') or '', p['name']),
#         }
#         if p.get('payment_reference') and 'payment_reference' in Pay._fields:
#             vals['payment_reference'] = p['payment_reference']
#         if rid(p.get('currency_id')):
#             vals['currency_id'] = self.currency(rid(p['currency_id'])).id
#         pay = Pay.create(vals)
#         # Without an outstanding account Odoo makes no journal entry, and the bill could never be closed.
#         if (rid(p.get('move_id')) or m.get('payment_state') == 'paid') and not pay.outstanding_account_id:
#             pay.outstanding_account_id = pay._get_outstanding_account(pay.payment_type)
#         pay.action_post()
#         self._link('account.payment', pid, pay)
#         self.created += 1
#         self._note(_('Payment created %(n)s for %(a)s', n=pay.name, a=p['amount']))
#         return pay

#     def _po_reconcile(self, move, other):
#         lines = (move.line_ids + other.line_ids).filtered(
#             lambda l: l.account_id.account_type in ('asset_receivable', 'liability_payable')
#             and not l.reconciled and l.parent_state == 'posted')
#         if len(lines.move_id) != 2:
#             return      # already settled
#         if len(lines.account_id) > 1:
#             self._warn(_('%(a)s and %(b)s use different payable accounts and could not be reconciled.',
#                          a=move.name, b=other.name))
#             return
#         lines.reconcile()
#         self._note(_('Reconciled %(i)s with %(p)s', i=move.name, p=other.name))

#     # --------------------------------------------- attachments and final status
#     def _po_attachments(self, rmodel, remote_id, rec):
#         """Same as _copy_attachments(), but Odoo 20 has no ir.attachment.datas any more: the file goes in 'raw'."""
#         rc, Att = self.rc, self.env['ir.attachment']
#         dom = [('res_model', '=', rmodel), ('res_id', '=', remote_id), ('type', '=', 'binary'),
#                ('res_field', '=', False)]
#         limit, copied = (self.cfg.attachment_max_mb or 10) * 1024 * 1024, 0
#         for a in rc.read('ir.attachment', rc.search('ir.attachment', dom),
#                          ['name', 'mimetype', 'file_size', 'description']):
#             if self._mapped('ir.attachment', a['id']):
#                 continue
#             if (a.get('file_size') or 0) > limit:
#                 self._warn(_('File %(f)s skipped: larger than %(m)s MB', f=a['name'], m=limit // (1024 * 1024)))
#                 continue
#             datas = rc.read_one('ir.attachment', a['id'], ['datas']).get('datas')
#             if not datas:
#                 self._warn(_('File %s is empty in Odoo 19, not copied', a['name']))
#                 continue
#             vals = {'name': a['name'], 'mimetype': a.get('mimetype') or False, 'type': 'binary',
#                     'description': a.get('description') or False, 'res_model': rec._name, 'res_id': rec.id}
#             vals.update({'datas': datas} if 'datas' in Att._fields else {'raw': base64.b64decode(datas)})
#             self._link('ir.attachment', a['id'], Att.create(vals))
#             copied += 1
#         if copied:
#             self.created += 1
#             self._note(_('%(n)s file(s) attached to %(r)s', n=copied, r=rec.display_name))

#     def _po_main_attachment(self, remote_id, move):
#         """Show the same PDF next to the bill as in Odoo 19."""
#         if 'message_main_attachment_id' not in move._fields or move.message_main_attachment_id:
#             return
#         main = rid(self.rc.read_one('account.move', remote_id, ['message_main_attachment_id'])
#                    .get('message_main_attachment_id'))
#         att = self._mapped('ir.attachment', main) if main else None
#         if att:
#             move.with_context(**self._PO_CONTEXT).write({'message_main_attachment_id': att.id})

#     def _sync_purchase_status(self, po, order, rlines, line_map):
#         """Received quantities, receipt status and billing status exactly as in Odoo 19."""
#         lines = self.env['purchase.order.line']
#         for l in rlines:
#             ll = line_map.get(l['id'])
#             if not ll or l.get('display_type') or l.get('qty_received') is None:
#                 continue
#             lines |= ll
#             manual = l['qty_received'] if ll.qty_received_method == 'manual' else 0.0
#             self._sql('UPDATE purchase_order_line SET qty_received=%s, qty_received_manual=%s WHERE id=%s',
#                       (l['qty_received'], manual, ll.id))
#         if lines:
#             lines.modified(['qty_received'])       # billed / to-bill quantities follow from it
#             self.env.flush_all()
#         for f in ('invoice_status', 'receipt_status', 'effective_date'):
#             if f in po and f in order._fields and order._fields[f].store:
#                 # f is one of the three constants above, never user input
#                 self._sql('UPDATE purchase_order SET ' + f + '=%s WHERE id=%s', (po[f] or None, order.id))

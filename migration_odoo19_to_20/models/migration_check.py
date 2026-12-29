"""Read-only verification of Odoo 19 against Odoo 20. Nothing is changed in either database."""
from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .client import rid, rids

TOL = 0.05
DOC_TYPES = [
    ('so', '1. Sales Order'), ('delivery', '2. Delivery'), ('invoice', '3. Customer Invoice'),
    ('cust_pay', '4. Customer Payment'), ('po', '5. Purchase Order'), ('receipt', '6. Receipt'),
    ('bill', '7. Vendor Bill'), ('vend_pay', '8. Vendor Payment'),
]
RESULTS = [('match', 'Matched'), ('mismatch', 'Mismatch'),
           ('missing', 'Missing in Odoo 20'), ('extra', 'Only in Odoo 20')]
MODELS = {'so': 'sale.order', 'po': 'purchase.order', 'delivery': 'stock.picking',
          'receipt': 'stock.picking', 'invoice': 'account.move', 'bill': 'account.move',
          'cust_pay': 'account.payment', 'vend_pay': 'account.payment'}
FLOWS = {
    'sales': dict(order='so', pick='delivery', move='invoice', pay='cust_pay',
                  types=('out_invoice', 'out_refund'), done='qty_delivered', qty='product_uom_qty'),
    'purchase': dict(order='po', pick='receipt', move='bill', pay='vend_pay',
                     types=('in_invoice', 'in_refund'), done='qty_received', qty='product_qty'),
}
# payment states that mean the same thing for this comparison
SAME = {'in_payment': 'paid', 'in_process': 'posted', 'paid': 'paid', 'reconciled': 'posted',
        'canceled': 'cancel', 'done_order': 'sale'}


def _text(value):
    """Display name of a remote many2one."""
    if isinstance(value, (list, tuple)) and len(value) > 1:
        return value[1] or ''
    if isinstance(value, dict):
        return value.get('display_name') or value.get('name') or ''
    return ''


class MigrationCheck(models.Model):
    _name = 'migration.check'
    _description = 'Odoo 19 / Odoo 20 Verification'
    _order = 'id desc'

    name = fields.Char(compute='_compute_name', store=True)
    config_id = fields.Many2one('migration.config', 'Connection', required=True, ondelete='cascade',
                                default=lambda s: s.env['migration.config'].search(
                                    [('state', '=', 'connected')], limit=1))
    date_from = fields.Date(required=True, default=lambda s: fields.Date.today().replace(day=1))
    date_to = fields.Date(required=True, default=lambda s: fields.Date.today())
    scope = fields.Selection([('both', 'Sales and Purchase'), ('sales', 'Sales only'),
                              ('purchase', 'Purchase only')], required=True, default='both')
    run_date = fields.Datetime('Last Run', readonly=True, copy=False)
    line_ids = fields.One2many('migration.check.line', 'check_id', copy=False)
    n_match = fields.Integer('Matched', readonly=True, copy=False)
    n_mismatch = fields.Integer('Mismatch', readonly=True, copy=False)
    n_missing = fields.Integer('Missing', readonly=True, copy=False)
    n_extra = fields.Integer('Only in 20', readonly=True, copy=False)
    match_rate = fields.Float('Match %', readonly=True, copy=False)
    summary = fields.Html(readonly=True, copy=False, sanitize=False)

    @api.depends('date_from', 'date_to', 'scope')
    def _compute_name(self):
        labels = dict(self._fields['scope'].selection)
        for rec in self:
            rec.name = '%s: %s to %s' % (labels.get(rec.scope), rec.date_from, rec.date_to)

    # ------------------------------------------------------------------ run
    def action_run(self):
        self.ensure_one()
        cfg = self.config_id
        if cfg.state != 'connected' or not cfg.remote_company_id:
            raise UserError(_('Test the connection and select the Odoo 19 company first.'))
        if self.date_from > self.date_to:
            raise UserError(_('The start date is after the end date.'))
        company = cfg.company_id
        env = self.with_context(allowed_company_ids=[company.id], active_test=False).env
        rc = cfg._client(with_company=True)
        maps = {(m.remote_model, m.remote_id): m.local_id
                for m in env['migration.map'].sudo().search([('config_id', '=', cfg.id)])}
        rows = []
        for flow in ('sales', 'purchase'):
            if self.scope in ('both', flow):
                rows += self._check_flow(env, rc, maps, flow)
        self.line_ids.unlink()
        env['migration.check.line'].create([dict(r, check_id=self.id) for r in rows])
        count = {k: sum(r['result'] == k for r in rows) for k, _label in RESULTS}
        self.write({
            'run_date': fields.Datetime.now(), 'summary': self._summary(rows),
            'n_match': count['match'], 'n_mismatch': count['mismatch'],
            'n_missing': count['missing'], 'n_extra': count['extra'],
            'match_rate': 100.0 * count['match'] / len(rows) if rows else 0.0,
        })
        return True

    def _check_flow(self, env, rc, maps, flow):
        f = FLOWS[flow]
        model = MODELS[f['order']]
        if model not in env:
            raise UserError(_('%s is not installed in Odoo 20.', model))
        company = self.config_id.company_id
        period = [('date_order', '>=', '%s 00:00:00' % self.date_from),
                  ('date_order', '<=', '%s 23:59:59' % self.date_to)]
        ids = rc.search(model, [('company_id', '=', self.config_id.remote_company_id.remote_id)] + period)
        orders = rc.read(model, ids, ['name', 'state', 'date_order', 'partner_id', 'currency_id',
                                      'amount_total', 'order_line', 'picking_ids', 'invoice_ids'])
        line_model = model + '.line'
        olines = {l['id']: l for l in rc.read(
            line_model, [i for o in orders for i in rids(o.get('order_line'))],
            ['display_type', f['qty'], f['done']])}
        picks = {p['id']: p for p in rc.read(
            'stock.picking', [i for o in orders for i in rids(o.get('picking_ids'))],
            ['name', 'state', 'partner_id', 'scheduled_date', 'move_ids'])}
        rmoves = {m['id']: m for m in rc.read(
            'stock.move', [i for p in picks.values() for i in rids(p.get('move_ids'))],
            ['state', 'product_uom_qty', 'quantity'])}
        invs = {m['id']: m for m in rc.read(
            'account.move', [i for o in orders for i in rids(o.get('invoice_ids'))],
            ['name', 'ref', 'move_type', 'state', 'payment_state', 'partner_id', 'invoice_date',
             'currency_id', 'amount_total', 'amount_residual', 'matched_payment_ids'])
            if m.get('move_type') in f['types']}
        inv_pays = self._remote_payments(rc, invs)
        pays = {p['id']: p for p in rc.read(
            'account.payment', sorted({i for s in inv_pays.values() for i in s}),
            ['name', 'state', 'date', 'amount', 'partner_id', 'currency_id'])}

        rows, seen = [], {k: set() for k in (f['order'], f['pick'], f['move'], f['pay'])}

        def add(kind, remote, rec, source, r_vals, l_vals):
            rows.append(self._row(kind, remote, rec, source, r_vals, l_vals))
            if rec:
                seen[kind].add(rec.id)

        for o in orders:
            rec = self._find(env, maps, f['order'], o, [('name', '=', o.get('name'))])
            rl = [olines[i] for i in rids(o.get('order_line'))
                  if i in olines and not olines[i].get('display_type')]
            r_vals = self._remote_vals(o, 'date_order', 'amount_total')
            r_vals.update(lines=len(rl), qty=sum(x.get(f['qty']) or 0 for x in rl),
                          done=sum(x.get(f['done']) or 0 for x in rl))
            l_vals = None
            if rec:
                ll = rec.order_line.filtered(lambda x: not x.display_type)
                l_vals = self._local_vals(rec, 'date_order', 'amount_total')
                l_vals.update(lines=len(ll), qty=sum(ll.mapped(f['qty'])), done=sum(ll.mapped(f['done'])))
            add(f['order'], o, rec, o.get('name'), r_vals, l_vals)

            for p in (picks[i] for i in rids(o.get('picking_ids')) if i in picks):
                lp = self._find(env, maps, f['pick'], p, [('name', '=', p.get('name'))])
                mv = [rmoves[i] for i in rids(p.get('move_ids')) if i in rmoves]
                rv = self._remote_vals(p, 'scheduled_date')
                rv.update(lines=len(mv), qty=sum(x.get('product_uom_qty') or 0 for x in mv),
                          done=sum(x.get('quantity') or 0 for x in mv if x.get('state') == 'done'))
                lv = None
                if lp:
                    lv = self._local_vals(lp, 'scheduled_date')
                    lv.update(lines=len(lp.move_ids), qty=sum(lp.move_ids.mapped('product_uom_qty')),
                              done=sum(lp.move_ids.filtered(lambda x: x.state == 'done').mapped('quantity')))
                add(f['pick'], p, lp, o.get('name'), rv, lv)

        order_of = {i: o.get('name') for o in orders for i in rids(o.get('invoice_ids'))}
        for m in invs.values():
            domain = [('move_type', '=', m['move_type']), ('name', '=', m.get('name'))]
            lm = self._find(env, maps, f['move'], m, domain if m.get('name') not in (False, None, '/') else None)
            rv = self._remote_vals(m, 'invoice_date', 'amount_total')
            rv.update(residual=m.get('amount_residual') or 0, payment=m.get('payment_state') or '')
            lv = None
            if lm:
                lv = self._local_vals(lm, 'invoice_date', 'amount_total')
                lv.update(residual=lm.amount_residual, payment=lm.payment_state or '')
            add(f['move'], m, lm, order_of.get(m['id']), rv, lv)

        for p in pays.values():
            # payments created by the migration keep the Odoo 19 number in the memo
            memo = 'memo' if 'memo' in env['account.payment']._fields else 'ref'
            domain = [(memo, 'like', '[%s]' % p['name'])] if p.get('name') else None
            lp = self._find(env, maps, f['pay'], p, domain)
            source = ', '.join(invs[i].get('name') or '' for i, s in inv_pays.items() if p['id'] in s)
            add(f['pay'], p, lp, source, self._remote_vals(p, 'date', 'amount'),
                self._local_vals(lp, 'date', 'amount') if lp else None)

        # ---------- records that exist only in Odoo 20
        local = env[model].search([('company_id', '=', company.id)] + period)
        all_orders = local | env[model].browse(list(seen[f['order']]))
        moves = all_orders.mapped('invoice_ids').filtered(lambda x: x.move_type in f['types'])
        pay_field = next((n for n in ('reconciled_payment_ids', 'matched_payment_ids')
                          if n in env['account.move']._fields), None)
        extras = [
            (f['order'], local, 'date_order', 'amount_total'),
            (f['pick'], all_orders.mapped('picking_ids') if 'picking_ids' in env[model]._fields
             else env['stock.picking'], 'scheduled_date', None),
            (f['move'], moves, 'invoice_date', 'amount_total'),
            (f['pay'], moves.mapped(pay_field) if pay_field else env['account.payment'], 'date', 'amount'),
        ]
        for kind, recs, date_f, amount_f in extras:
            for rec in recs.filtered(lambda x: x.id not in seen[kind]):
                rows.append(self._row(kind, None, rec, '', None, self._local_vals(rec, date_f, amount_f)))
        return rows

    def _remote_payments(self, rc, invs):
        """{odoo19 invoice id: set of odoo19 payment ids}."""
        res = {i: set(rids(m.get('matched_payment_ids'))) for i, m in invs.items()}
        ids = list(invs)
        for start in range(0, len(ids), 200):
            chunk = ids[start:start + 200]
            rec_ids = rc.search('account.partial.reconcile', [
                '|', ('debit_move_id.move_id', 'in', chunk), ('credit_move_id.move_id', 'in', chunk)])
            recs = rc.read('account.partial.reconcile', rec_ids, ['debit_move_id', 'credit_move_id'])
            line_ids = {rid(r[k]) for r in recs for k in ('debit_move_id', 'credit_move_id')}
            lines = {l['id']: l for l in rc.read('account.move.line', list(line_ids),
                                                  ['move_id', 'payment_id'])}
            for r in recs:
                pair = [lines.get(rid(r[k]), {}) for k in ('debit_move_id', 'credit_move_id')]
                for own, other in (pair, pair[::-1]):
                    move_id = rid(own.get('move_id'))
                    if move_id in res and rid(other.get('payment_id')):
                        res[move_id].add(rid(other['payment_id']))
        return res

    # ------------------------------------------------------------------ helpers
    def _find(self, env, maps, kind, remote, domain):
        """Migration ID map first, otherwise the same number in the same company."""
        Model = env[MODELS[kind]]
        local_id = maps.get((MODELS[kind], remote['id']))
        rec = Model.browse(local_id).exists() if local_id else Model
        if not rec and domain:
            rec = Model.search(domain + [('company_id', '=', self.config_id.company_id.id)], limit=1)
        return rec

    def _remote_vals(self, d, date_f, amount_f=None):
        vals = {'name': d.get('name') or d.get('ref') or '#%s' % d['id'], 'state': d.get('state') or '',
                'date': str(d.get(date_f) or '')[:10], 'partner': _text(d.get('partner_id'))}
        if amount_f:
            vals['amount'] = d.get(amount_f) or 0.0
            vals['currency'] = _text(d.get('currency_id'))
        return vals

    def _local_vals(self, rec, date_f, amount_f=None):
        vals = {'name': rec.display_name if not rec.name or rec.name == '/' else rec.name,
                'state': rec.state or '', 'date': str(rec[date_f] or '')[:10],
                'partner': rec.partner_id.display_name or ''}
        if amount_f:
            vals['amount'] = rec[amount_f]
            vals['currency'] = rec.currency_id.name or ''
        return vals

    def _row(self, kind, remote, rec, source, r, l):
        row = {'doc_type': kind, 'source': source or '',
               'res_model': rec._name if rec else False, 'res_id': rec.id if rec else 0}
        for prefix, vals in (('v19', r), ('v20', l)):
            if vals:
                row.update({prefix + '_name': vals['name'], prefix + '_state': vals['state'],
                            prefix + '_amount': vals.get('amount', 0.0), prefix + '_qty': vals.get('qty', 0.0)})
        row['partner'] = (r or l)['partner']
        row['date'] = (r or l)['date'] or False
        row['difference'] = row.get('v20_amount', 0.0) - row.get('v19_amount', 0.0)
        if not l:
            return dict(row, result='missing', note=_('Not found in Odoo 20'))
        if not r:
            return dict(row, result='extra', note=_('No matching Odoo 19 record for this period or order'))
        notes = []

        def norm(v):
            return SAME.get(v, v)

        if norm(r['state']) != norm(l['state']):
            notes.append(_('Status %(a)s / %(b)s', a=r['state'], b=l['state']))
        for key, label in (('amount', _('Amount')), ('residual', _('Open balance')), ('lines', _('Line count')),
                           ('qty', _('Quantity')), ('done', _('Delivered / received / done qty'))):
            if key in r and abs((r[key] or 0) - (l.get(key) or 0)) > TOL:
                notes.append(_('%(k)s %(a)s / %(b)s', k=label, a=round(r[key], 2), b=round(l.get(key) or 0, 2)))
        if 'payment' in r and norm(r['payment']) != norm(l.get('payment')):
            notes.append(_('Payment status %(a)s / %(b)s', a=r['payment'], b=l.get('payment')))
        if r['date'] and r['date'] != l['date']:
            notes.append(_('Date %(a)s / %(b)s', a=r['date'], b=l['date']))
        if r.get('currency') and r['currency'] != l.get('currency'):
            notes.append(_('Currency %(a)s / %(b)s', a=r['currency'], b=l.get('currency')))
        if r['partner'] and r['partner'].strip().lower() != l['partner'].strip().lower():
            notes.append(_('Partner %(a)s / %(b)s', a=r['partner'], b=l['partner']))
        return dict(row, result='mismatch' if notes else 'match',
                    note=(_('Odoo 19 / Odoo 20: ') + '; '.join(notes)) if notes else '')

    def _summary(self, rows):
        head = ['Document', 'Odoo 19', 'Odoo 20', 'Matched', 'Mismatch', 'Missing', 'Only in 20',
                'Amount 19', 'Amount 20', 'Difference']
        out = Markup('<table class="table table-sm table-bordered text-end"><thead class="table-light"><tr>')
        out += Markup('').join(Markup('<th>%s</th>') % h for h in head) + Markup('</tr></thead><tbody>')
        for kind, label in DOC_TYPES:
            sub = [r for r in rows if r['doc_type'] == kind]
            if not sub:
                continue
            n = {k: sum(r['result'] == k for r in sub) for k, _label in RESULTS}
            a19 = sum(r.get('v19_amount', 0.0) for r in sub)
            a20 = sum(r.get('v20_amount', 0.0) for r in sub)
            cells = [len(sub) - n['extra'], len(sub) - n['missing'], n['match'], n['mismatch'], n['missing'],
                     n['extra'], '{:,.2f}'.format(a19), '{:,.2f}'.format(a20), '{:,.2f}'.format(a20 - a19)]
            ok = n['match'] == len(sub)
            out += Markup('<tr class="%s"><td class="text-start">%s</td>') % (
                'table-success' if ok else 'table-warning', label)
            out += Markup('').join(Markup('<td>%s</td>') % c for c in cells) + Markup('</tr>')
        out += Markup('</tbody></table>')
        if not rows:
            return Markup('<p>No orders found in this date range.</p>')
        return out + Markup('<p class="text-muted">Amounts are in document currencies and are added as they are.</p>')

    # ------------------------------------------------------------------ buttons
    def _open_lines(self, result=None):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Verification Lines'),
                'res_model': 'migration.check.line', 'view_mode': 'list,pivot,form',
                'domain': [('check_id', '=', self.id)] + ([('result', '=', result)] if result else []),
                'context': {'search_default_group_type': 1}}

    def action_view_all(self):
        return self._open_lines()

    def action_view_match(self):
        return self._open_lines('match')

    def action_view_mismatch(self):
        return self._open_lines('mismatch')

    def action_view_missing(self):
        return self._open_lines('missing')

    def action_view_extra(self):
        return self._open_lines('extra')


class MigrationCheckLine(models.Model):
    _name = 'migration.check.line'
    _description = 'Verification Line'
    _order = 'doc_type, date, id'
    _rec_name = 'v19_name'

    check_id = fields.Many2one('migration.check', required=True, ondelete='cascade', index=True)
    doc_type = fields.Selection(DOC_TYPES, 'Document', readonly=True)
    result = fields.Selection(RESULTS, readonly=True)
    source = fields.Char('Order / Invoice', readonly=True)
    partner = fields.Char(readonly=True)
    date = fields.Date(readonly=True)
    v19_name = fields.Char('Odoo 19 Number', readonly=True)
    v20_name = fields.Char('Odoo 20 Number', readonly=True)
    v19_state = fields.Char('19 Status', readonly=True)
    v20_state = fields.Char('20 Status', readonly=True)
    v19_amount = fields.Float('19 Amount', readonly=True)
    v20_amount = fields.Float('20 Amount', readonly=True)
    difference = fields.Float(readonly=True)
    v19_qty = fields.Float('19 Qty', readonly=True)
    v20_qty = fields.Float('20 Qty', readonly=True)
    note = fields.Char('What differs', readonly=True)
    res_model = fields.Char(readonly=True)
    res_id = fields.Integer(readonly=True)

    def action_open_record(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': self.res_model,
                'res_id': self.res_id, 'view_mode': 'form'}

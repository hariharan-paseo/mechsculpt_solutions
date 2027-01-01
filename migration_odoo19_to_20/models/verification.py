"""Read-only comparison of Odoo 14 and Odoo 20: sales order, delivery, invoice, payment."""
from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .client import RemoteClient, rid

TOL = 0.05
DOCS = [('so', '1. Sales Order'), ('delivery', '2. Delivery'), ('invoice', '3. Customer Invoice'),
        ('payment', '4. Customer Payment')]
MODELS = {'so': 'sale.order', 'delivery': 'stock.picking', 'invoice': 'account.move', 'payment': 'account.payment'}
RESULTS = [('match', 'Matched'), ('mismatch', 'Mismatch'), ('missing', 'Missing in Odoo 20'),
           ('extra', 'Only in Odoo 20')]


def _state(kind, value):
    if kind == 'payment':       # Odoo 14 'posted' = Odoo 20 'in_process' / 'paid'
        return value if value in ('draft',) else 'cancel' if value in ('cancel', 'canceled') else 'posted'
    return {'done': 'sale', 'in_payment': 'paid'}.get(value, value) if kind != 'delivery' else value


class Mig14Check(models.Model):
    _name = 'mig14.check'
    _description = 'Odoo 14 / Odoo 20 Verification'
    _order = 'id desc'

    name = fields.Char(compute='_compute_name', store=True)
    config_id = fields.Many2one('mig14.config', 'Setup (company)', required=True, ondelete='cascade',
                                default=lambda s: s.env['mig14.config'].search([('state', '=', 'connected')], limit=1))
    all_companies = fields.Boolean('All Companies', help='Check every connected setup of the same Odoo 14 database.')
    date_from = fields.Date(required=True, default=lambda s: fields.Date.today().replace(month=1, day=1))
    date_to = fields.Date(required=True, default=lambda s: fields.Date.today())
    run_date = fields.Datetime('Last Run', readonly=True, copy=False)
    line_ids = fields.One2many('mig14.check.line', 'check_id', copy=False)
    n_match = fields.Integer('Matched', readonly=True, copy=False)
    n_mismatch = fields.Integer('Mismatch', readonly=True, copy=False)
    n_missing = fields.Integer('Missing', readonly=True, copy=False)
    n_extra = fields.Integer('Only in 20', readonly=True, copy=False)
    match_rate = fields.Float('Match %', readonly=True, copy=False)
    summary = fields.Html(readonly=True, copy=False, sanitize=False)

    @api.depends('config_id', 'all_companies', 'date_from', 'date_to')
    def _compute_name(self):
        for rec in self:
            who = _('All Companies') if rec.all_companies else rec.config_id.company_id.name
            rec.name = '%s: %s to %s' % (who, rec.date_from, rec.date_to)

    def action_run(self):
        self.ensure_one()
        if self.date_from > self.date_to:
            raise UserError(_('The start date is after the end date.'))
        configs = self.config_id
        if self.all_companies:
            configs = self.env['mig14.config'].search([('state', '=', 'connected')]).filtered(
                lambda c: c.source_key() == self.config_id.source_key())
        rows, sections = [], []
        for cfg in configs:
            cfg._check_ready()
            found = self._check_company(cfg)
            rows += found
            sections.append(Markup('<h4 class="mt-3">%s</h4>') % cfg.company_id.name + self._summary(found))
        self.line_ids.unlink()
        self.env['mig14.check.line'].create([dict(r, check_id=self.id) for r in rows])
        count = {k: sum(r['result'] == k for r in rows) for k, _label in RESULTS}
        self.write({'run_date': fields.Datetime.now(), 'summary': Markup('').join(sections),
                    'n_match': count['match'], 'n_mismatch': count['mismatch'], 'n_missing': count['missing'],
                    'n_extra': count['extra'],
                    'match_rate': 100.0 * count['match'] / len(rows) if rows else 0.0})
        return True

    # ------------------------------------------------------------------
    def _check_company(self, cfg):
        company = cfg.company_id
        env = self.with_context(allowed_company_ids=[company.id], active_test=False).env
        rcid = cfg.remote_company_id.remote_id
        rc = RemoteClient(cfg.url, cfg.database, cfg.username, cfg.sudo().api_key, [rcid])
        maps = {(m.remote_model, m.remote_id): m.local_id
                for m in env['mig14.map'].sudo().search([('source', '=', cfg.source_key())])}
        period = [('date_order', '>=', '%s 00:00:00' % self.date_from),
                  ('date_order', '<=', '%s 23:59:59' % self.date_to)]
        orders = rc.read('sale.order', rc.search('sale.order', [('company_id', '=', rcid)] + period), [
            'name', 'state', 'date_order', 'partner_id', 'currency_id', 'amount_total', 'order_line',
            'picking_ids', 'invoice_ids'])
        olines = {l['id']: l for l in rc.read(
            'sale.order.line', [i for o in orders for i in o['order_line']],
            ['display_type', 'product_uom_qty', 'qty_delivered'])}
        picks = {p['id']: p for p in rc.read(
            'stock.picking', [i for o in orders for i in o['picking_ids']],
            ['name', 'state', 'partner_id', 'scheduled_date', 'move_lines'])}
        rmoves = {m['id']: m for m in rc.read(
            'stock.move', [i for p in picks.values() for i in p['move_lines']],
            ['state', 'product_uom_qty', 'quantity_done'])}
        # invoices of those orders, plus customer invoices of the period without an order
        inv_ids = {i for o in orders for i in o['invoice_ids']}
        inv_ids |= set(rc.search('account.move', [
            ('company_id', '=', rcid), ('move_type', 'in', ['out_invoice', 'out_refund']),
            ('invoice_date', '>=', str(self.date_from)), ('invoice_date', '<=', str(self.date_to))]))
        invs = {m['id']: m for m in rc.read('account.move', sorted(inv_ids), [
            'name', 'move_type', 'state', 'payment_state', 'partner_id', 'invoice_date', 'currency_id',
            'amount_total', 'amount_residual'])}
        inv_pays = self._remote_payments(rc, invs)
        pays = {p['id']: p for p in rc.read(
            'account.payment', sorted({i for s in inv_pays.values() for i in s}),
            ['name', 'state', 'date', 'amount', 'partner_id', 'currency_id'])}

        rows, seen = [], {k: set() for k in MODELS}

        def find(kind, remote, domain):
            Model = env[MODELS[kind]]
            local = maps.get((MODELS[kind], remote['id']))
            rec = Model.browse(local).exists() if local else Model
            if not rec and domain:
                rec = Model.search(domain + [('company_id', '=', company.id)], limit=1)
            return rec

        def add(kind, remote, rec, source, r, l):
            rows.append(self._row(company, kind, remote, rec, source, r, l))
            if rec:
                seen[kind].add(rec.id)

        def rvals(d, date_f, amount_f=None):
            v = {'name': d.get('name') or '#%s' % d['id'], 'state': d.get('state') or '',
                 'date': str(d.get(date_f) or '')[:10],
                 'partner': d['partner_id'][1] if d.get('partner_id') else ''}
            if amount_f:
                v.update(amount=d.get(amount_f) or 0.0,
                         currency=d['currency_id'][1] if d.get('currency_id') else '')
            return v

        for o in orders:
            rec = find('so', o, [('name', '=', o['name'])])
            rl = [olines[i] for i in o['order_line'] if i in olines and not olines[i].get('display_type')]
            r = rvals(o, 'date_order', 'amount_total')
            r.update(lines=len(rl), qty=sum(x['product_uom_qty'] for x in rl),
                     done=sum(x.get('qty_delivered') or 0 for x in rl))
            l = None
            if rec:
                ll = rec.order_line.filtered(lambda x: not x.display_type)
                l = self._local(rec, 'date_order', 'amount_total')
                l.update(lines=len(ll), qty=sum(ll.mapped('product_uom_qty')),
                         done=sum(ll.mapped('qty_delivered')))
            add('so', o, rec, o['name'], r, l)
            for p in (picks[i] for i in o['picking_ids'] if i in picks):
                lp = find('delivery', p, [('name', '=', p['name'])])
                mv = [rmoves[i] for i in p['move_lines'] if i in rmoves]
                r = rvals(p, 'scheduled_date')
                r.update(lines=len(mv), qty=sum(x['product_uom_qty'] for x in mv),
                         done=sum(x.get('quantity_done') or 0 for x in mv if x['state'] == 'done'))
                l = None
                if lp:
                    l = self._local(lp, 'scheduled_date')
                    l.update(lines=len(lp.move_ids), qty=sum(lp.move_ids.mapped('product_uom_qty')),
                             done=sum(lp.move_ids.filtered(lambda x: x.state == 'done').mapped('quantity')))
                add('delivery', p, lp, o['name'], r, l)

        order_of = {i: o['name'] for o in orders for i in o['invoice_ids']}
        for m in invs.values():
            named = m.get('name') not in (False, '/')
            lm = find('invoice', m, [('name', '=', m['name']), ('move_type', '=', m['move_type'])]
                      if named else None)
            r = rvals(m, 'invoice_date', 'amount_total')
            r.update(residual=m.get('amount_residual') or 0.0, payment=m.get('payment_state') or '')
            l = None
            if lm:
                l = self._local(lm, 'invoice_date', 'amount_total')
                l.update(residual=lm.amount_residual, payment=lm.payment_state or '')
            add('invoice', m, lm, order_of.get(m['id'], ''), r, l)

        for p in pays.values():
            tag = '[%s]' % p['name']
            lp = find('payment', p, ['|', ('name', '=', p['name']), ('memo', 'like', tag)])
            source = ', '.join(invs[i]['name'] or '' for i, s in inv_pays.items() if p['id'] in s)
            add('payment', p, lp, source, rvals(p, 'date', 'amount'),
                self._local(lp, 'date', 'amount') if lp else None)

        self._attachments(env, rc, rows)

        # ---------- only in Odoo 20
        local_orders = env['sale.order'].search([('company_id', '=', company.id)] + period)
        all_orders = local_orders | env['sale.order'].browse(list(seen['so']))
        local_inv = env['account.move'].search([
            ('company_id', '=', company.id), ('move_type', 'in', ['out_invoice', 'out_refund']),
            ('invoice_date', '>=', self.date_from), ('invoice_date', '<=', self.date_to)])
        moves = local_inv | all_orders.invoice_ids
        pay_field = next(f for f in ('reconciled_payment_ids', 'matched_payment_ids')
                         if f in env['account.move']._fields)
        for kind, recs, date_f, amount_f in [
                ('so', local_orders, 'date_order', 'amount_total'),
                ('delivery', all_orders.picking_ids, 'scheduled_date', None),
                ('invoice', moves, 'invoice_date', 'amount_total'),
                ('payment', moves.mapped(pay_field), 'date', 'amount')]:
            for rec in recs.filtered(lambda x: x.id not in seen[kind]):
                rows.append(self._row(company, kind, None, rec, '', None, self._local(rec, date_f, amount_f)))
        return rows

    def _remote_payments(self, rc, invs):
        res = {i: set() for i in invs}
        ids = list(invs)
        for start in range(0, len(ids), 200):
            chunk = ids[start:start + 200]
            found = rc.search('account.partial.reconcile', [
                '|', ('debit_move_id.move_id', 'in', chunk), ('credit_move_id.move_id', 'in', chunk)])
            recs = rc.read('account.partial.reconcile', found, ['debit_move_id', 'credit_move_id'])
            line_ids = {rid(r[k]) for r in recs for k in ('debit_move_id', 'credit_move_id')}
            lines = {l['id']: l for l in rc.read('account.move.line', list(line_ids), ['move_id', 'payment_id'])}
            for r in recs:
                pair = [lines.get(rid(r[k]), {}) for k in ('debit_move_id', 'credit_move_id')]
                for own, other in (pair, pair[::-1]):
                    move = rid(own.get('move_id'))
                    if move in res and rid(other.get('payment_id')):
                        res[move].add(rid(other['payment_id']))
        return res

    def _local(self, rec, date_f, amount_f=None):
        v = {'name': rec.name if rec.name and rec.name != '/' else rec.display_name, 'state': rec.state or '',
             'date': str(rec[date_f] or '')[:10], 'partner': rec.partner_id.display_name or ''}
        if amount_f:
            v.update(amount=rec[amount_f], currency=rec.currency_id.name or '')
        return v

    def _row(self, company, kind, remote, rec, source, r, l):
        row = {'company_id': company.id, 'doc_type': kind, 'source': source,
               'remote_id': remote['id'] if remote else 0, 'res_model': rec._name if rec else False,
               'res_id': rec.id if rec else 0, 'partner': (r or l)['partner'], 'date': (r or l)['date'] or False}
        for prefix, v in (('v14', r), ('v20', l)):
            if v:
                row.update({prefix + '_name': v['name'], prefix + '_state': v['state'],
                            prefix + '_amount': v.get('amount', 0.0)})
        row['difference'] = row.get('v20_amount', 0.0) - row.get('v14_amount', 0.0)
        day = (r or l)['date']
        row['month'] = day[:7]
        row['quarter'] = '%s Q%s' % (day[:4], (int(day[5:7]) + 2) // 3) if day else ''
        if not l:
            return dict(row, result='missing', note=_('Not found in Odoo 20'))
        if not r:
            return dict(row, result='extra', note=_('No matching Odoo 14 record'))
        notes = []
        if _state(kind, r['state']) != _state(kind, l['state']):
            notes.append(_('Status %(a)s / %(b)s', a=r['state'], b=l['state']))
        for key, label in (('amount', _('Amount')), ('residual', _('Open balance')), ('lines', _('Lines')),
                           ('qty', _('Quantity')), ('done', _('Delivered qty'))):
            if key in r and abs(r[key] - l.get(key, 0.0)) > TOL:
                notes.append(_('%(k)s %(a)s / %(b)s', k=label, a=round(r[key], 2), b=round(l.get(key, 0.0), 2)))
        if 'payment' in r and _state('invoice', r['payment']) != _state('invoice', l['payment']):
            notes.append(_('Payment status %(a)s / %(b)s', a=r['payment'], b=l['payment']))
        if r['date'] != l['date']:
            notes.append(_('Date %(a)s / %(b)s', a=r['date'], b=l['date']))
        if r.get('currency') and r['currency'] != l.get('currency'):
            notes.append(_('Currency %(a)s / %(b)s', a=r['currency'], b=l.get('currency')))
        if r['partner'].strip().lower() != l['partner'].strip().lower():
            notes.append(_('Partner %(a)s / %(b)s', a=r['partner'], b=l['partner']))
        return dict(row, result='mismatch' if notes else 'match', note='; '.join(notes))

    def _attachments(self, env, rc, rows):
        for kind, model in MODELS.items():
            group = [r for r in rows if r['doc_type'] == kind and r['res_id'] and r['remote_id']]
            if not group:
                continue
            theirs, ours = {}, {}
            found = rc.search('ir.attachment', [('res_model', '=', model), ('type', '=', 'binary'),
                                                ('res_id', 'in', [r['remote_id'] for r in group])])
            for a in rc.read('ir.attachment', found, ['res_id']):
                theirs[a['res_id']] = theirs.get(a['res_id'], 0) + 1
            for a in env['ir.attachment'].sudo().search([
                    ('res_model', '=', model), ('res_field', '=', False), ('type', '=', 'binary'),
                    ('res_id', 'in', [r['res_id'] for r in group])]):
                ours[a.res_id] = ours.get(a.res_id, 0) + 1
            for r in group:
                r['v14_files'], r['v20_files'] = theirs.get(r['remote_id'], 0), ours.get(r['res_id'], 0)
                if r['v20_files'] < r['v14_files']:
                    text = _('Attachments %(a)s / %(b)s', a=r['v14_files'], b=r['v20_files'])
                    r['note'] = '; '.join(filter(None, [r['note'], text]))
                    r['result'] = 'mismatch'

    def _summary(self, rows):
        if not rows:
            return Markup('<p>No records in this date range.</p>')
        head = ['Document', 'Odoo 14', 'Odoo 20', 'Matched', 'Mismatch', 'Missing', 'Only in 20',
                'Amount 14', 'Amount 20', 'Difference']
        out = Markup('<table class="table table-sm table-bordered text-end"><thead><tr>%s</tr></thead><tbody>') % \
            Markup('').join(Markup('<th>%s</th>') % h for h in head)
        for kind, label in DOCS:
            sub = [r for r in rows if r['doc_type'] == kind]
            if not sub:
                continue
            n = {k: sum(r['result'] == k for r in sub) for k, _label in RESULTS}
            a14 = sum(r.get('v14_amount', 0.0) for r in sub)
            a20 = sum(r.get('v20_amount', 0.0) for r in sub)
            cells = [len(sub) - n['extra'], len(sub) - n['missing'], n['match'], n['mismatch'], n['missing'],
                     n['extra'], '{:,.2f}'.format(a14), '{:,.2f}'.format(a20), '{:,.2f}'.format(a20 - a14)]
            out += Markup('<tr class="%s"><td class="text-start">%s</td>%s</tr>') % (
                'table-success' if n['match'] == len(sub) else 'table-warning', label,
                Markup('').join(Markup('<td>%s</td>') % c for c in cells))
        return out + Markup('</tbody></table>')

    def _open_lines(self, result=None):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Verification Lines'), 'res_model': 'mig14.check.line',
                'view_mode': 'list,pivot,form',
                'domain': [('check_id', '=', self.id)] + ([('result', '=', result)] if result else []),
                'context': {'search_default_group_company': 1, 'search_default_group_type': 2}}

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


class Mig14CheckLine(models.Model):
    _name = 'mig14.check.line'
    _description = 'Odoo 14 Verification Line'
    _order = 'company_id, doc_type, date, id'
    _rec_name = 'v14_name'

    check_id = fields.Many2one('mig14.check', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one('res.company', 'Company', readonly=True)
    doc_type = fields.Selection(DOCS, 'Document', readonly=True)
    result = fields.Selection(RESULTS, readonly=True)
    source = fields.Char('Order / Invoice', readonly=True)
    partner = fields.Char(readonly=True)
    date = fields.Date(readonly=True)
    month = fields.Char(readonly=True)
    quarter = fields.Char(readonly=True)
    v14_name = fields.Char('Odoo 14 Number', readonly=True)
    v20_name = fields.Char('Odoo 20 Number', readonly=True)
    v14_state = fields.Char('14 Status', readonly=True)
    v20_state = fields.Char('20 Status', readonly=True)
    v14_amount = fields.Float('14 Amount', readonly=True)
    v20_amount = fields.Float('20 Amount', readonly=True)
    difference = fields.Float(readonly=True)
    v14_files = fields.Integer('14 Files', readonly=True)
    v20_files = fields.Integer('20 Files', readonly=True)
    note = fields.Char('What differs', readonly=True)
    remote_id = fields.Integer('Odoo 14 ID', readonly=True)
    res_model = fields.Char(readonly=True)
    res_id = fields.Integer(readonly=True)

    def action_open_record(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': self.res_model, 'res_id': self.res_id,
                'view_mode': 'form'}

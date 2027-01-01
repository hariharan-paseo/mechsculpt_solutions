"""Read-only verification of Odoo 19 against Odoo 20. Nothing is changed in either database."""
import calendar
from datetime import date

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .client import RemoteClient, rid, rids

TOL = 0.05
DOC_TYPES = [
    ('so', '1. Sales Order'), ('delivery', '2. Delivery'), ('invoice', '3. Customer Invoice'),
    ('cust_pay', '4. Customer Payment'), ('po', '5. Purchase Order'), ('receipt', '6. Receipt'),
    ('bill', '7. Vendor Bill'), ('vend_pay', '8. Vendor Payment'), ('expense', '9. Expense'),
]
MONTHS = [(str(i), calendar.month_name[i]) for i in range(1, 13)]
RESULTS = [('match', 'Matched'), ('mismatch', 'Mismatch'),
           ('missing', 'Missing in Odoo 20'), ('extra', 'Only in Odoo 20')]
MODELS = {'so': 'sale.order', 'po': 'purchase.order', 'delivery': 'stock.picking',
          'receipt': 'stock.picking', 'invoice': 'account.move', 'bill': 'account.move',
          'cust_pay': 'account.payment', 'vend_pay': 'account.payment', 'expense': 'hr.expense'}
FLOWS = {
    'sales': dict(order='so', pick='delivery', move='invoice', pay='cust_pay',
                  types=('out_invoice', 'out_refund'), done='qty_delivered', qty='product_uom_qty'),
    'purchase': dict(order='po', pick='receipt', move='bill', pay='vend_pay',
                     types=('in_invoice', 'in_refund'), done='qty_received', qty='product_qty'),
}
# States that mean the same thing for this comparison (Odoo 19 vs Odoo 20).
# In Odoo 20, invoice/payment "paid" was renamed to "reconciled" — treat them as equal.
SAME = {
    'in_payment': 'paid',
    'in_process': 'posted',
    'paid': 'paid',
    'reconciled': 'paid',   # Odoo 20 equivalent of Odoo 19 "paid"
    'canceled': 'cancel',
    'cancel': 'cancel',
    'done_order': 'sale',
}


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
    all_companies = fields.Boolean('All Companies',
                                   help='Compare every Odoo 19 company with the Odoo 20 company of the same name.')
    company_id = fields.Many2one('res.company', 'Odoo 20 Company', compute='_compute_companies',
                                 store=True, readonly=False)
    remote_company_id = fields.Many2one('migration.remote.company', 'Odoo 19 Company',
                                        compute='_compute_companies', store=True, readonly=False,
                                        domain="[('config_id', '=', config_id)]")
    date_from = fields.Date(required=True, default=lambda s: fields.Date.today().replace(day=1))
    date_to = fields.Date(required=True, default=lambda s: fields.Date.today())
    scope = fields.Selection([('both', 'All (Sales, Purchase, Expenses)'), ('sales', 'Sales only'),
                              ('purchase', 'Purchase only'), ('expense', 'Expenses only')],
                             required=True, default='both')
    period_type = fields.Selection([('custom', 'Custom dates'), ('month', 'Month'), ('quarter', 'Quarter'),
                                    ('year', 'Whole year')], 'Period', required=True, default='custom')
    year = fields.Integer(required=True, default=lambda s: fields.Date.today().year)
    month = fields.Selection(MONTHS, default=lambda s: str(fields.Date.today().month))
    quarter = fields.Selection([('1', 'Q1'), ('2', 'Q2'), ('3', 'Q3'), ('4', 'Q4')], default='1')
    fy_start = fields.Selection([('1', 'January (Jan - Dec)'), ('4', 'April (Apr - Mar)')], 'Year starts in',
                                required=True, default='1')
    breakdown = fields.Selection([('none', 'No breakdown'), ('quarter', 'Quarter wise (Q1 - Q4)'),
                                  ('month', 'Month wise')], 'Show', required=True, default='none')
    check_files = fields.Boolean('Check attachments', default=True)
    check_employee = fields.Boolean('Compare employee names',
                                    help='Leave off if employees were renamed or re-assigned in Odoo 20.')
    run_date = fields.Datetime('Last Run', readonly=True, copy=False)
    line_ids = fields.One2many('migration.check.line', 'check_id', copy=False)
    n_match = fields.Integer('Matched', readonly=True, copy=False)
    n_mismatch = fields.Integer('Mismatch', readonly=True, copy=False)
    n_missing = fields.Integer('Missing', readonly=True, copy=False)
    n_extra = fields.Integer('Only in 20', readonly=True, copy=False)
    match_rate = fields.Float('Match %', readonly=True, copy=False)
    summary = fields.Html(readonly=True, copy=False, sanitize=False)
    fix_log = fields.Text('Last Fix', readonly=True, copy=False)

    @api.depends('config_id')
    def _compute_companies(self):
        for rec in self:
            rec.company_id = rec.config_id.company_id
            rec.remote_company_id = rec.config_id.remote_company_id

    # ------------------------------------------------------------------ period
    def _period_dates(self):
        """(first day, last day) of the chosen month / quarter / year."""
        start = int(self.fy_start or 1)
        if self.period_type == 'month':
            first, count = int(self.month or 1), 1
            year = self.year
        else:
            count = 3 if self.period_type == 'quarter' else 12
            offset = 3 * (int(self.quarter or 1) - 1) if self.period_type == 'quarter' else 0
            year = self.year + (start - 1 + offset) // 12
            first = (start - 1 + offset) % 12 + 1
        last = first + count - 1
        end_year, end_month = year + (last - 1) // 12, (last - 1) % 12 + 1
        return date(year, first, 1), date(end_year, end_month, calendar.monthrange(end_year, end_month)[1])

    @api.onchange('period_type', 'year', 'month', 'quarter', 'fy_start')
    def _onchange_period(self):
        if self.period_type != 'custom' and 1900 < self.year < 2200:
            self.date_from, self.date_to = self._period_dates()

    @api.onchange('period_type')
    def _onchange_period_type(self):
        if self.period_type == 'year' and self.breakdown == 'none':
            self.breakdown = 'quarter'

    def _periods_of(self, day):
        """(quarter label, month label) of a date, following the chosen year start."""
        day = fields.Date.to_date(day)
        start = int(self.fy_start or 1)
        year = day.year if day.month >= start else day.year - 1
        label = str(year) if start == 1 else 'FY%s-%02d' % (year, (year + 1) % 100)
        return ('%s Q%s' % (label, (day.month - start) % 12 // 3 + 1),
                '%s-%02d %s' % (day.year, day.month, calendar.month_abbr[day.month]))

    def _all_periods(self):
        index = 0 if self.breakdown == 'quarter' else 1
        day, out = self.date_from.replace(day=1), []
        while day <= self.date_to:
            label = self._periods_of(day)[index]
            if label not in out:
                out.append(label)
            day = date(day.year + day.month // 12, day.month % 12 + 1, 1)
        return out

    def _company_pairs(self):
        """[(Odoo 20 company, Odoo 19 company)], [Odoo 19 names without a partner]."""
        cfg = self.config_id
        if not self.all_companies:
            if not (self.company_id and self.remote_company_id):
                raise UserError(_('Select the Odoo 20 company and the Odoo 19 company.'))
            if self.company_id not in self.env.user.company_ids:
                raise UserError(_('You have no access to %s.', self.company_id.name))
            return [(self.company_id, self.remote_company_id)], []

        def key(name):
            return ' '.join((name or '').lower().split())

        local = {key(c.name): c for c in self.env.user.company_ids}
        pairs, unmatched = [], []
        for remote in cfg.remote_company_ids:
            company = cfg.company_id if remote == cfg.remote_company_id else local.get(key(remote.name))
            if company and company in self.env.user.company_ids:
                pairs.append((company, remote))
            else:
                unmatched.append(remote.name)
        return pairs, unmatched

    @api.depends('date_from', 'date_to', 'scope', 'company_id', 'all_companies')
    def _compute_name(self):
        labels = dict(self._fields['scope'].selection)
        for rec in self:
            company = _('All Companies') if rec.all_companies else rec.company_id.name
            rec.name = '%s - %s: %s to %s' % (company, labels.get(rec.scope), rec.date_from, rec.date_to)

    # ------------------------------------------------------------------ run
    def action_run(self):
        self.ensure_one()
        cfg = self.config_id
        if cfg.state != 'connected':
            raise UserError(_('Test the connection first.'))
        if self.period_type != 'custom':
            self.date_from, self.date_to = self._period_dates()
        if self.date_from > self.date_to:
            raise UserError(_('The start date is after the end date.'))
        pairs, unmatched = self._company_pairs()
        # ID maps of every connection to this same Odoo 19 database (one connection per company is common)
        configs = self.env['migration.config'].search(
            [('url', '=', cfg.url), ('database', '=', cfg.database)])
        maps = {(m.remote_model, m.remote_id): m.local_id
                for m in self.env['migration.map'].sudo().search([('config_id', 'in', configs.ids)])}
        rows, sections = [], []
        for company, remote in pairs:
            env = self.with_context(allowed_company_ids=[company.id], active_test=False).env
            rc = RemoteClient(cfg.url, cfg.database, cfg.api_key, remote.remote_id)
            found = []
            for flow in ('sales', 'purchase'):
                if self.scope in ('both', flow):
                    found += self._check_flow(env, rc, maps, flow, remote.remote_id)
            if self.scope in ('both', 'expense'):
                found += self._check_expenses(env, rc, maps, remote.remote_id)
            if self.check_files:
                self._check_attachments(env, rc, found)
            for r in found:
                day = r.pop('period_date', None) or r['date']
                if day:
                    r['quarter'], r['month'] = self._periods_of(day)
            rows += [dict(r, company_id=company.id) for r in found]
            sections.append(Markup('<h4 class="mt-3">%s <small class="text-muted">(Odoo 19: %s)</small></h4>')
                            % (company.name, remote.name) + self._summary(found) + self._period_summary(found))
        if unmatched:
            sections.append(Markup('<div class="alert alert-warning">Not checked, no Odoo 20 company '
                                   'with the same name: %s</div>') % ', '.join(unmatched))
        self.line_ids.unlink()
        env['migration.check.line'].create([dict(r, check_id=self.id) for r in rows])
        count = {k: sum(r['result'] == k for r in rows) for k, _label in RESULTS}
        self.write({
            'run_date': fields.Datetime.now(), 'summary': Markup('').join(sections),
            'n_match': count['match'], 'n_mismatch': count['mismatch'],
            'n_missing': count['missing'], 'n_extra': count['extra'],
            'match_rate': 100.0 * count['match'] / len(rows) if rows else 0.0,
        })
        return True

    def _check_flow(self, env, rc, maps, flow, remote_company):
        f = FLOWS[flow]
        model = MODELS[f['order']]
        if model not in env:
            raise UserError(_('%s is not installed in Odoo 20.', model))
        company = env.company
        period = [('date_order', '>=', '%s 00:00:00' % self.date_from),
                  ('date_order', '<=', '%s 23:59:59' % self.date_to)]
        ids = rc.search(model, [('company_id', '=', remote_company)] + period)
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

        def add(kind, remote, rec, source, r_vals, l_vals, day=None):
            row = self._row(kind, remote, rec, source, r_vals, l_vals)
            row.update(remote_id=remote['id'], period_date=str(day or '')[:10])
            rows.append(row)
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
            add(f['order'], o, rec, o.get('name'), r_vals, l_vals, o.get('date_order'))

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
                add(f['pick'], p, lp, o.get('name'), rv, lv, o.get('date_order'))

        order_of = {i: o.get('name') for o in orders for i in rids(o.get('invoice_ids'))}
        day_of = {i: o.get('date_order') for o in orders for i in rids(o.get('invoice_ids'))}
        for m in invs.values():
            domain = [('move_type', '=', m['move_type']), ('name', '=', m.get('name'))]
            lm = self._find(env, maps, f['move'], m, domain if m.get('name') not in (False, None, '/') else None)
            rv = self._remote_vals(m, 'invoice_date', 'amount_total')
            rv.update(residual=m.get('amount_residual') or 0, payment=m.get('payment_state') or '')
            lv = None
            if lm:
                lv = self._local_vals(lm, 'invoice_date', 'amount_total')
                lv.update(residual=lm.amount_residual, payment=lm.payment_state or '')
            add(f['move'], m, lm, order_of.get(m['id']), rv, lv, day_of.get(m['id']))

        for p in pays.values():
            # payments created by the migration keep the Odoo 19 number in the memo
            memo = 'memo' if 'memo' in env['account.payment']._fields else 'ref'
            domain = [(memo, 'like', '[%s]' % p['name'])] if p.get('name') else None
            lp = self._find(env, maps, f['pay'], p, domain)
            source = ', '.join(invs[i].get('name') or '' for i, s in inv_pays.items() if p['id'] in s)
            add(f['pay'], p, lp, source, self._remote_vals(p, 'date', 'amount'),
                self._local_vals(lp, 'date', 'amount') if lp else None,
                next((day_of.get(i) for i, s in inv_pays.items() if p['id'] in s), None))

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
                row = self._row(kind, None, rec, '', None, self._local_vals(rec, date_f, amount_f))
                linked = all_orders.filtered(
                    lambda o: rec in (o.picking_ids if 'picking_ids' in o._fields else rec.browse())
                    if rec._name == 'stock.picking' else
                    rec in o.invoice_ids if rec._name == 'account.move' else False)[:1]
                row['period_date'] = str((linked.date_order if linked else rec[date_f]) or '')[:10]
                rows.append(row)
        return rows

    # ------------------------------------------------------------------ expenses
    def _check_expenses(self, env, rc, maps, remote_company):
        Expense = env['hr.expense']
        period = [('date', '>=', str(self.date_from)), ('date', '<=', str(self.date_to))]
        ids = rc.search('hr.expense', [('company_id', '=', remote_company)] + period)
        remote = rc.read('hr.expense', ids, ['name', 'state', 'date', 'employee_id', 'currency_id',
                                             'total_amount_currency', 'tax_amount_currency'])

        def vals(name, state, day, employee, amount, tax, currency):
            return {'name': name or '', 'state': state or '', 'date': str(day or '')[:10], 'partner': employee or '',
                    'amount': amount or 0.0, 'tax': tax or 0.0, 'currency': currency or ''}

        def local(rec):
            # sudo: the employee may belong to another company
            return vals(rec.name, rec.state, rec.date, rec.sudo().employee_id.name, rec.total_amount_currency,
                        rec.tax_amount_currency, rec.currency_id.name)

        rows, seen, later = [], set(), []

        def add(e, rec):
            r = vals(e.get('name'), e.get('state'), e.get('date'), _text(e.get('employee_id')),
                     e.get('total_amount_currency'), e.get('tax_amount_currency'), _text(e.get('currency_id')))
            r['skip_partner'] = not self.check_employee
            row = self._row('expense', e, rec, '', r, local(rec) if rec else None)
            row.update(remote_id=e['id'], period_date=r['date'])
            rows.append(row)

        for e in remote:            # first the ones linked by the migration
            local_id = maps.get(('hr.expense', e['id']))
            rec = Expense.browse(local_id).exists() if local_id else Expense
            if rec:
                seen.add(rec.id)
                add(e, rec)
            else:
                later.append(e)
        for e in later:             # then same description, date and amount, each used once
            rec = Expense.search([('company_id', '=', env.company.id), ('name', '=', e.get('name')),
                                  ('date', '=', e.get('date')), ('id', 'not in', list(seen))]).filtered(
                lambda x: abs(x.total_amount_currency - (e.get('total_amount_currency') or 0)) <= TOL)[:1]
            seen.update(rec.ids)
            add(e, rec)
        for rec in Expense.search([('company_id', '=', env.company.id), ('id', 'not in', list(seen))] + period):
            row = self._row('expense', None, rec, '', None, local(rec))
            row['period_date'] = str(rec.date or '')
            rows.append(row)
        return rows

    # ------------------------------------------------------------------ attachments
    def _check_attachments(self, env, rc, rows):
        """A record with fewer files in Odoo 20 than in Odoo 19 is a mismatch."""
        by_model = {}
        for r in rows:
            if r.get('remote_id') and r.get('res_id'):
                by_model.setdefault(r['res_model'], []).append(r)
        for model, group in by_model.items():
            theirs, ours = {}, {}
            ids = [r['remote_id'] for r in group]
            for i in range(0, len(ids), 500):
                found = rc.search('ir.attachment', [('res_model', '=', model), ('res_id', 'in', ids[i:i + 500]),
                                                    ('type', '=', 'binary')])
                for a in rc.read('ir.attachment', found, ['res_id']):
                    theirs[a['res_id']] = theirs.get(a['res_id'], 0) + 1
            for a in env['ir.attachment'].sudo().search([
                    ('res_model', '=', model), ('res_id', 'in', [r['res_id'] for r in group]),
                    ('res_field', '=', False), ('type', '=', 'binary')]):
                ours[a.res_id] = ours.get(a.res_id, 0) + 1
            for r in group:
                r['v19_files'], r['v20_files'] = theirs.get(r['remote_id'], 0), ours.get(r['res_id'], 0)
                if r['v20_files'] < r['v19_files']:
                    # files Odoo 19 itself can no longer read cannot be migrated: do not count them
                    ids_19 = rc.search('ir.attachment', [('res_model', '=', model), ('res_id', '=', r['remote_id']),
                                                         ('type', '=', 'binary')])
                    for f in rc.read('ir.attachment', ids_19, ['file_size']):
                        if f.get('file_size') and not rc.read_one('ir.attachment', f['id'], ['datas']).get('datas'):
                            r['v19_files'] -= 1
                if r['v20_files'] < r['v19_files']:
                    note = _('Attachments %(a)s / %(b)s', a=r['v19_files'], b=r['v20_files'])
                    r['note'] = '%s; %s' % (r['note'], note) if r['note'] else _('Odoo 19 / Odoo 20: ') + note
                    r['result'] = 'mismatch'

    def _period_summary(self, rows):
        """Documents against periods, all quarters (or months) side by side."""
        if self.breakdown == 'none' or not rows:
            return Markup('')
        key = 'quarter' if self.breakdown == 'quarter' else 'month'
        periods = self._all_periods()
        outside = any(r.get(key) not in periods for r in rows)
        columns = periods + (['Other dates'] if outside else []) + ['Total']
        out = Markup('<div style="overflow-x:auto"><table class="table table-sm table-bordered text-center">'
                     '<thead class="table-light"><tr><th class="text-start">Document</th>%s</tr></thead><tbody>') % (
            Markup('').join(Markup('<th>%s</th>') % c for c in columns))
        for kind, label in DOC_TYPES:
            sub = [r for r in rows if r['doc_type'] == kind]
            if not sub:
                continue
            out += Markup('<tr><td class="text-start">%s</td>') % label
            for column in columns:
                part = sub if column == 'Total' else [
                    r for r in sub if (r.get(key) == column if column != 'Other dates' else r.get(key) not in periods)]
                if not part:
                    out += Markup('<td class="text-muted">-</td>')
                    continue
                bad = sum(r['result'] != 'match' for r in part)
                out += Markup('<td class="%s"><b>%s / %s</b><br/><small>%s / %s</small><br/><small>%s</small></td>') % (
                    'table-warning' if bad else 'table-success',
                    sum(r['result'] != 'extra' for r in part), sum(r['result'] != 'missing' for r in part),
                    '{:,.2f}'.format(sum(r.get('v19_amount', 0.0) for r in part)),
                    '{:,.2f}'.format(sum(r.get('v20_amount', 0.0) for r in part)),
                    _('%s to check', bad) if bad else _('matched'))
            out += Markup('</tr>')
        return out + Markup('</tbody></table></div><p class="text-muted">Each cell: count in Odoo 19 / Odoo 20, '
                            'then amount in Odoo 19 / Odoo 20.</p>')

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
            rec = Model.search(domain + [('company_id', '=', env.company.id)], limit=1)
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
                           ('tax', _('Tax amount')), ('qty', _('Quantity')), ('done', _('Delivered / received / done qty'))):
            if key in r and abs((r[key] or 0) - (l.get(key) or 0)) > TOL:
                notes.append(_('%(k)s %(a)s / %(b)s', k=label, a=round(r[key], 2), b=round(l.get(key) or 0, 2)))
        if 'payment' in r and norm(r['payment']) != norm(l.get('payment')):
            notes.append(_('Payment status %(a)s / %(b)s', a=r['payment'], b=l.get('payment')))
        if r['date'] and r['date'] != l['date']:
            notes.append(_('Date %(a)s / %(b)s', a=r['date'], b=l['date']))
        if r.get('currency') and r['currency'] != l.get('currency'):
            notes.append(_('Currency %(a)s / %(b)s', a=r['currency'], b=l.get('currency')))
        if not r.get('skip_partner') and r['partner'] and l.get('partner'):
            a = r['partner'].strip().lower()
            b = l['partner'].strip().lower()
            # Delivery/receipt: treat as match when one name contains the other
            # (child delivery address vs commercial partner naming differences).
            if a != b and a not in b and b not in a:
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
            return Markup('<p>No records found in this date range.</p>')
        return out + Markup('<p class="text-muted">Amounts are in document currencies and are added as they are.</p>')

    # ------------------------------------------------------------------ fix
    def action_fix(self):
        """Make status and tax of EXISTING Odoo 20 records equal to Odoo 19. Nothing is created."""
        self.ensure_one()
        cfg = self.config_id
        todo = self.line_ids.filtered(lambda x: x.result == 'mismatch' and x.res_id and x.remote_id)
        if not todo:
            raise UserError(_('Nothing to fix. Click "Run Check" first.'))
        configs = self.env['migration.config'].search([('url', '=', cfg.url), ('database', '=', cfg.database)])
        maps = {(m.remote_model, m.remote_id): m.local_id
                for m in self.env['migration.map'].sudo().search([('config_id', 'in', configs.ids)])}
        pairs, _unmatched = self._company_pairs()
        done, problems = [], []
        for company, remote in pairs:
            env = self.with_context(allowed_company_ids=[company.id], active_test=False,
                                    tracking_disable=True, mail_notrack=True).env
            rc = RemoteClient(cfg.url, cfg.database, cfg.api_key, remote.remote_id)
            for line in todo.filtered(lambda x: x.company_id == company):
                rec = env[line.res_model].browse(line.res_id).exists()
                if not rec:
                    continue
                label = '%s (%s)' % (line.v20_name, company.name)
                try:
                    with env.cr.savepoint():
                        changed, issues = self._fix_record(env, rc, maps, line.remote_id, rec)
                except Exception as exc:  # noqa
                    changed, issues = [], [str(exc)]
                    env.invalidate_all()
                done += ['%s: %s' % (label, c) for c in changed]
                problems += ['%s: %s' % (label, i) for i in issues]
        self.action_run()
        text = [_('%s change(s) made.', len(done))] + done[:300]
        if problems:
            text += ['', _('%s item(s) not changed:', len(problems))] + problems[:300]
        self.fix_log = '\n'.join(text)
        return True

    def _local_taxes(self, env, rc, maps, ids):
        """The existing Odoo 20 taxes for these Odoo 19 taxes, or None. Taxes are never created here."""
        out = env['account.tax']
        for data in rc.read('account.tax', ids, ['name', 'type_tax_use', 'amount', 'amount_type']):
            tax = out.browse(maps.get(('account.tax', data['id']))).exists()
            if tax.company_id != env.company:
                tax = out.search([('company_id', '=', env.company.id), ('name', '=ilike', data['name']),
                                  ('type_tax_use', '=', data['type_tax_use']),
                                  ('amount_type', '=', data['amount_type']), ('amount', '=', data['amount'])], limit=1)
            if not tax:
                return None
            out |= tax
        return out if len(out) == len(set(ids)) else None

    def _set_sql(self, records, **values):
        """Write a status as history: no procurement, stock move or journal entry is triggered."""
        if not records:
            return
        records.env.flush_all()
        columns = ', '.join('%s=%%s' % name for name in values)
        records.env.cr.execute('UPDATE %s SET %s WHERE id IN %%s' % (records._table, columns),
                               [*values.values(), tuple(records.ids)])
        records.env.invalidate_all()

    def _fix_record(self, env, rc, maps, remote_id, rec):
        fields_of = {
            'hr.expense': ['state', 'tax_ids'],
            'sale.order': ['state', 'order_line'], 'purchase.order': ['state', 'order_line'],
            'stock.picking': ['state', 'move_ids'],
            'account.move': ['state', 'invoice_line_ids', 'payment_state'],
            'account.payment': ['state'],
        }
        data = rc.read(rec._name, [remote_id], fields_of[rec._name])
        if not data:
            return [], [_('not found in Odoo 19')]
        data = data[0]
        state = data.get('state')
        if rec._name == 'hr.expense':
            return self._fix_expense(env, rc, maps, data, rec.sudo())
        if rec._name in ('sale.order', 'purchase.order'):
            return self._fix_order(env, rc, maps, data, rec)
        if rec._name == 'stock.picking':
            return self._fix_picking(rc, data, rec)
        if rec._name == 'account.move':
            return self._fix_move(env, rc, maps, data, rec)
        if SAME.get(state, state) != SAME.get(rec.state, rec.state):
            return [], [_('payment status %(a)s / %(b)s: check this payment by hand', a=state, b=rec.state)]
        return [], []

    def _fix_expense(self, env, rc, maps, data, rec):
        changed, issues = [], []
        want = self._local_taxes(env, rc, maps, data.get('tax_ids') or [])
        if want is None:
            issues.append(_('tax does not exist in Odoo 20; run "Migrate Taxes" first'))
        elif set(rec.tax_ids.ids) != set(want.ids):
            if rec.account_move_id:
                issues.append(_('already has a journal entry, tax not changed'))
            else:
                old = ', '.join(rec.tax_ids.mapped('name')) or _('no tax')
                rec.write({'tax_ids': [(6, 0, want.ids)]})
                changed.append(_('tax %(a)s -> %(b)s', a=old, b=', '.join(want.mapped('name')) or _('no tax')))
        state = data.get('state')
        if SAME.get(state, state) != SAME.get(rec.state, rec.state):
            approval = {'draft': None, 'submitted': 'submitted', 'approved': 'approved', 'refused': 'refused',
                        'posted': 'approved', 'in_payment': 'approved', 'paid': 'approved'}
            if rec.account_move_id:
                issues.append(_('status follows its journal entry, not changed'))
            elif state not in approval or state not in dict(rec._fields['state'].selection):
                issues.append(_('status %s is not available in Odoo 20', state))
            else:
                old = rec.state
                self._set_sql(rec, state=state, approval_state=approval[state])
                extra = _(' (status only, no journal entry)') if state in ('posted', 'in_payment', 'paid') else ''
                changed.append(_('status %(a)s -> %(b)s', a=old, b=state) + extra)
        return changed, issues

    def _fix_line_taxes(self, env, rc, maps, model, remote_ids, lines, locked):
        changed, issues = [], []
        data = sorted(rc.read(model, remote_ids, ['sequence', 'tax_ids', 'display_type']),
                      key=lambda x: (x.get('sequence') or 0, x['id']))
        data = [d for d in data if d.get('display_type') in (False, None, 'product')]
        lines = lines.filtered(lambda x: not x.display_type or x.display_type == 'product').sorted(
            lambda x: (x.sequence, x.id))
        for index, source in enumerate(data):
            line = lines.browse(maps.get((model, source['id']))) & lines
            if not line and len(data) == len(lines):
                line = lines[index]
            if not line:
                issues.append(_('a line could not be matched, tax not checked'))
                continue
            want = self._local_taxes(env, rc, maps, source.get('tax_ids') or [])
            if want is None:
                issues.append(_('tax does not exist in Odoo 20; run "Migrate Taxes" first'))
            elif set(line.tax_ids.ids) != set(want.ids):
                if locked:
                    issues.append(_('tax differs but the entry is posted, not changed'))
                else:
                    line.write({'tax_ids': [(6, 0, want.ids)]})
                    changed.append(_('line tax set to %s', ', '.join(want.mapped('name')) or _('no tax')))
        return changed, issues

    def _fix_order(self, env, rc, maps, data, rec):
        changed, issues = self._fix_line_taxes(env, rc, maps, rec._name + '.line', rids(data.get('order_line')),
                                               rec.order_line, False)
        state = data.get('state')
        if state != rec.state and state in dict(rec._fields['state'].selection):
            old = rec.state
            self._set_sql(rec, state=state)
            changed.append(_('status %(a)s -> %(b)s', a=old, b=state))
        return changed, issues

    def _fix_picking(self, rc, data, rec):
        state = data.get('state')
        if state == rec.state:
            return [], []
        if rec.state == 'done':
            return [], [_('is done in Odoo 20 but %s in Odoo 19, not reversed', state)]
        old, moves = rec.state, rec.move_ids
        if state == 'done':
            source = rc.read('stock.move', rids(data.get('move_ids')), ['product_uom_qty', 'quantity'])
            full = all(abs((m.get('product_uom_qty') or 0) - (m.get('quantity') or 0)) <= TOL for m in source)
            if not full:
                return [], [_('was delivered / received only in part in Odoo 19, check by hand')]
            for move in moves:
                self._set_sql(move, state='done', quantity=move.product_uom_qty, picked=True)
        else:
            self._set_sql(moves, state=state)
        self._set_sql(rec, state=state)
        return [_('status %(a)s -> %(b)s (no stock impact)', a=old, b=state)], []

    def _fix_move(self, env, rc, maps, data, rec):
        state = data.get('state')
        changed, issues = self._fix_line_taxes(env, rc, maps, 'account.move.line', rids(data.get('invoice_line_ids')),
                                               rec.invoice_line_ids, rec.state != 'draft')
        if state != rec.state:
            if state == 'posted' and rec.state == 'draft':
                try:
                    with env.cr.savepoint():
                        rec.action_post()
                    changed.append(_('posted'))
                except Exception as exc:  # noqa
                    env.invalidate_all()
                    issues.append(_('could not be posted: %s', exc))
            elif state == 'cancel' and rec.state == 'draft':
                rec.button_cancel()
                changed.append(_('cancelled'))
            else:
                issues.append(_('status %(a)s / %(b)s, not reversed', a=state, b=rec.state))
        paid, ours = data.get('payment_state'), rec.payment_state
        if rec.state == 'posted' and SAME.get(paid, paid) != SAME.get(ours, ours):
            issues.append(_('payment status %(a)s / %(b)s: run the Sales / Purchase job to add the payment',
                            a=paid, b=ours))
        return changed, issues

    # ------------------------------------------------------------------ buttons
    def _open_lines(self, result=None):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Verification Lines'),
                'res_model': 'migration.check.line', 'view_mode': 'list,pivot,form',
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


class MigrationCheckLine(models.Model):
    _name = 'migration.check.line'
    _description = 'Verification Line'
    _order = 'company_id, doc_type, date, id'
    _rec_name = 'v19_name'

    check_id = fields.Many2one('migration.check', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one('res.company', 'Company', readonly=True, index=True)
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
    remote_id = fields.Integer(readonly=True)
    quarter = fields.Char(readonly=True, index=True)
    month = fields.Char(readonly=True, index=True)
    v19_files = fields.Integer('19 Files', readonly=True)
    v20_files = fields.Integer('20 Files', readonly=True)
    res_model = fields.Char(readonly=True)
    res_id = fields.Integer(readonly=True)

    def action_open_record(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': self.res_model,
                'res_id': self.res_id, 'view_mode': 'form'}

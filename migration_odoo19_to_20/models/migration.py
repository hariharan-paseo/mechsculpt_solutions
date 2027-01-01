import json
import logging
import re

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .client import RemoteClient
from .migrator import CTX, Migrator, where

_logger = logging.getLogger(__name__)

JOB_TYPES = [('contacts', 'Contacts'), ('products', 'Products'), ('sales', 'Sales + Deliveries + Invoices'),
             ('deliveries', 'Deliveries'), ('invoices', 'Invoices'), ('payments', 'Payments')]


class Mig14Company(models.Model):
    _name = 'mig14.company'
    _description = 'Odoo 14 Company'

    config_id = fields.Many2one('mig14.config', required=True, ondelete='cascade')
    remote_id = fields.Integer(required=True)
    name = fields.Char(required=True)


class Mig14Map(models.Model):
    _name = 'mig14.map'
    _description = 'Odoo 14 -> Odoo 20 ID mapping'

    source = fields.Char(required=True, index=True)
    remote_model = fields.Char(required=True, index=True)
    remote_id = fields.Integer(required=True, index=True)
    local_model = fields.Char(required=True)
    local_id = fields.Integer(required=True)
    adopted = fields.Boolean(help='The record existed in Odoo 20 before the migration.')

    _remote_uniq = models.Constraint('UNIQUE(source, remote_model, remote_id)', 'Record already mapped.')


class Mig14Log(models.Model):
    _name = 'mig14.log'
    _description = 'Odoo 14 Migration Log'
    _order = 'id desc'

    job_id = fields.Many2one('mig14.job', ondelete='cascade', index=True)
    remote_id = fields.Integer('Odoo 14 ID')
    remote_name = fields.Char('Record')
    status = fields.Selection([('success', 'Migrated'), ('skipped', 'Skipped'), ('warning', 'Warning'),
                               ('failed', 'Failed')], required=True, index=True)
    message = fields.Text()
    res_model = fields.Char()
    res_id = fields.Integer()

    def action_open_record(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': self.res_model, 'res_id': self.res_id,
                'view_mode': 'form'}


class Mig14Config(models.Model):
    _name = 'mig14.config'
    _description = 'Odoo 14 Migration'

    name = fields.Char(required=True, default='Odoo 14 Migration')
    url = fields.Char('Odoo 14 URL', required=True)
    database = fields.Char('Odoo 14 Database', required=True)
    username = fields.Char('Odoo 14 Login', required=True)
    api_key = fields.Char('Password / API Key', required=True)
    state = fields.Selection([('draft', 'Not connected'), ('connected', 'Connected')], default='draft',
                             readonly=True, copy=False)
    company_id = fields.Many2one('res.company', 'Odoo 20 Company', required=True,
                                 default=lambda self: self.env.company)
    remote_company_ids = fields.One2many('mig14.company', 'config_id')
    remote_company_id = fields.Many2one('mig14.company', 'Odoo 14 Company', domain="[('config_id', '=', id)]")
    date_from = fields.Date('Records From', help='Sales, deliveries, invoices, payments. Empty = no limit.')
    date_to = fields.Date('Records To')
    batch_size = fields.Integer(default=50, required=True)
    include_bills = fields.Boolean('Also vendor bills and vendor payments')
    create_users = fields.Boolean('Create missing salespersons (archived)', default=True)
    copy_attachments = fields.Boolean('Copy attachments', default=True)
    fix_posted = fields.Boolean('Correct posted invoices to match Odoo 14',
                                help='On a re-run: reset to draft, correct tax / rounding, post and reconcile again.')
    attachment_max_mb = fields.Integer('Max file size (MB)', default=25)
    job_field = fields.Char('Odoo 14 job number field', default='job_code')
    header_product_field = fields.Char('Odoo 20 header product field',
                                       help='Technical name. Empty = the only product field on the header.')
    default_job_id = fields.Many2one('account.analytic.account', 'Job number when Odoo 14 has none')
    extra_order_fields = fields.Char('Extra sale order fields',
                                     help='x_field or x_field14:field20, comma separated')
    extra_invoice_fields = fields.Char('Extra invoice fields',
                                       help='x_field or x_field14:field20, comma separated')
    job_ids = fields.One2many('mig14.job', 'config_id')

    def source_key(self):
        url = re.sub(r'^https?://', '', (self.url or '').strip().lower()).rstrip('/')
        return '%s|%s' % (url, (self.database or '').strip())

    def _client(self):
        return RemoteClient(self.url, self.database, self.username, self.api_key)

    def action_test_connection(self):
        self.ensure_one()
        client = self._client()
        uid = client.connect()
        user = client.read_one('res.users', uid, ['company_ids'])
        companies = client.read('res.company', user['company_ids'], ['name'])
        existing = {c.remote_id: c for c in self.remote_company_ids}
        for comp in companies:
            if comp['id'] in existing:
                existing[comp['id']].name = comp['name']
            else:
                self.env['mig14.company'].create(
                    {'config_id': self.id, 'remote_id': comp['id'], 'name': comp['name']})
        if not self.remote_company_id:
            match = self.remote_company_ids.filtered(
                lambda c: c.name.strip().casefold() == self.company_id.name.strip().casefold())
            self.remote_company_id = (match or self.remote_company_ids)[:1]
        self.state = 'connected'
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'title': _('Connected'), 'type': 'success',
            'message': _('Odoo %(v)s: %(n)s company(ies) found.', v=client.version(), n=len(companies)),
            'next': {'type': 'ir.actions.client', 'tag': 'reload'}}}

    def action_create_company_configs(self):
        """One configuration per Odoo 14 company that has an Odoo 20 company of the same name."""
        self.ensure_one()
        self._check_ready()
        done, missing = [], []
        for remote in self.remote_company_ids:
            local = self.env['res.company'].search([]).filtered(
                lambda c: c.name.strip().casefold() == remote.name.strip().casefold())[:1]
            if not local:
                missing.append(remote.name)
                continue
            if self.search_count([('company_id', '=', local.id), ('url', '=', self.url),
                                  ('database', '=', self.database)]):
                continue
            new = self.copy({'name': 'Odoo 14 - %s' % local.name, 'company_id': local.id,
                             'remote_company_id': False,
                             'default_job_id': False})
            for c in self.remote_company_ids:
                rec = self.env['mig14.company'].create(
                    {'config_id': new.id, 'remote_id': c.remote_id, 'name': c.name})
                if c.remote_id == remote.remote_id:
                    new.remote_company_id = rec
            new.state = 'connected'
            done.append(local.name)
        message = _('Created: %s.', ', '.join(done) or '-')
        if missing:
            message += _(' Create these companies in Odoo 20 first: %s', ', '.join(missing))
        return {'type': 'ir.actions.client', 'tag': 'display_notification',
                'params': {'title': _('Companies'), 'message': message, 'sticky': True}}

    def _check_ready(self):
        if self.state != 'connected' or not self.remote_company_id:
            raise UserError(_('Test the connection and select the Odoo 14 company first.'))
        if self.company_id not in self.env.user.company_ids:
            raise UserError(_('Your user has no access to company %s.', self.company_id.name))

    def _start(self, job_type, required=True):
        self.ensure_one()
        self._check_ready()
        job = self.env['mig14.job'].create({
            'name': '%s - %s' % (dict(JOB_TYPES)[job_type], self.company_id.name),
            'config_id': self.id, 'job_type': job_type, 'date_from': self.date_from, 'date_to': self.date_to,
            'batch_size': max(1, self.batch_size), 'user_id': self.env.user.id})
        ids = job._remote_ids()
        if not ids:
            job.unlink()
            if required:
                raise UserError(_('Nothing to migrate for this selection.'))
            return False
        job._queue(ids)
        return job

    def _open(self, job):
        return {'type': 'ir.actions.act_window', 'res_model': 'mig14.job', 'res_id': job.id, 'view_mode': 'form'}

    def action_contacts(self):
        return self._open(self._start('contacts'))

    def action_products(self):
        return self._open(self._start('products'))

    def action_sales(self):
        return self._open(self._start('sales'))

    def action_deliveries(self):
        return self._open(self._start('deliveries'))

    def action_invoices(self):
        return self._open(self._start('invoices'))

    def action_payments(self):
        return self._open(self._start('payments'))

    def action_all(self):
        for job_type, _label in JOB_TYPES:
            self._start(job_type, required=False)
        return self.action_view_jobs()

    def action_view_jobs(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Jobs'), 'res_model': 'mig14.job',
                'view_mode': 'list,form', 'domain': [('config_id', '=', self.id)]}

    def action_fix_sequences(self):
        """Move Odoo 20 counters past the migrated numbers, so new documents do not collide."""
        self.ensure_one()
        company = self.company_id
        pairs = [(self.env['ir.sequence'].search([('code', '=', 'sale.order'),
                                                  ('company_id', 'in', [company.id, False])],
                                                 order='company_id', limit=1),
                  self.env['sale.order'].search([('company_id', '=', company.id)]).mapped('name'))]
        for ptype in self.env['stock.picking.type'].search([('company_id', '=', company.id)]):
            names = self.env['stock.picking'].search([('picking_type_id', '=', ptype.id)]).mapped('name')
            pairs.append((ptype.sequence_id, names))
        changed = []
        for seq, names in pairs:
            if not seq:
                continue
            prefix = (seq.prefix or '').split('%')[0]
            numbers = [int(m.group(1)) for m in (re.search(r'(\d+)$', n or '') for n in names
                                                 if (n or '').startswith(prefix)) if m]
            if numbers and max(numbers) >= seq.number_next_actual:
                seq.sudo().number_next_actual = max(numbers) + 1
                changed.append('%s -> %s' % (seq.name, max(numbers) + 1))
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'title': _('Sequences'), 'message': '; '.join(changed) or _('Already up to date.'), 'sticky': True}}


class Mig14Job(models.Model):
    _name = 'mig14.job'
    _description = 'Odoo 14 Migration Job'
    _order = 'id desc'

    name = fields.Char(required=True)
    config_id = fields.Many2one('mig14.config', required=True, ondelete='cascade')
    job_type = fields.Selection(JOB_TYPES, required=True)
    state = fields.Selection([('running', 'Running'), ('paused', 'Paused'), ('done', 'Done'),
                              ('cancelled', 'Cancelled')], default='paused', required=True)
    user_id = fields.Many2one('res.users', 'Run as')
    date_from = fields.Date()
    date_to = fields.Date()
    batch_size = fields.Integer(default=50)
    remote_ids = fields.Text()
    total = fields.Integer(readonly=True)
    cursor = fields.Integer('Processed', readonly=True)
    n_success = fields.Integer('Migrated', readonly=True)
    n_skipped = fields.Integer('Skipped', readonly=True)
    n_warning = fields.Integer('Warnings', readonly=True)
    n_failed = fields.Integer('Failed', readonly=True)
    progress = fields.Float(compute='_compute_progress')
    log_ids = fields.One2many('mig14.log', 'job_id')

    @api.depends('cursor', 'total')
    def _compute_progress(self):
        for job in self:
            job.progress = 100.0 * job.cursor / job.total if job.total else 0.0

    def _migrator(self):
        config = self.config_id
        user = self.user_id or self.env.user
        # the setup's company stays the active one; the user's other companies are only readable
        companies = [config.company_id.id] + (user.company_ids - config.company_id).ids
        ctx = dict(self.env.context, allowed_company_ids=companies, **CTX)
        env = self.env(user=user.id, context=ctx)
        return Migrator(env, config.with_env(env))

    def _remote_ids(self):
        self.ensure_one()
        mig = self._migrator()
        rc, company = mig.rc, ('company_id', '=', mig.rcid)
        shared = ['|', ('company_id', '=', False), company]

        def dated(field, stamp=False):
            out = []
            if self.date_from:
                out.append((field, '>=', '%s%s' % (self.date_from, ' 00:00:00' if stamp else '')))
            if self.date_to:
                out.append((field, '<=', '%s%s' % (self.date_to, ' 23:59:59' if stamp else '')))
            return out

        if self.job_type == 'contacts':
            return rc.search('res.partner', shared)
        if self.job_type == 'products':
            return rc.search('product.product', shared)
        if self.job_type == 'sales':
            return rc.search('sale.order', [company] + dated('date_order', True), 'date_order, id')
        if self.job_type == 'deliveries':
            return rc.search('stock.picking', [company, '|', ('picking_type_code', '=', 'outgoing'),
                                               ('sale_id', '!=', False)] + dated('scheduled_date', True))
        if self.job_type == 'invoices':
            # refunds after invoices, so they can be reconciled together
            dom = [company, ('move_type', 'in', mig.invoice_types())] + dated('date')
            return rc.search('account.move', dom, 'move_type, date, id')
        dom = [company, ('state', '=', 'posted'), ('is_internal_transfer', '=', False)] + dated('date')
        if not mig.cfg.include_bills:
            dom.append(('partner_type', '=', 'customer'))
        return rc.search('account.payment', dom)

    def _queue(self, ids):
        self.write({'remote_ids': json.dumps(ids), 'total': len(ids), 'cursor': 0, 'state': 'running',
                    'n_success': 0, 'n_skipped': 0, 'n_warning': 0, 'n_failed': 0})
        self._trigger()

    def _trigger(self):
        cron = self.env.ref('migration_odoo14_to_odoo20.ir_cron_mig14', raise_if_not_found=False)
        if cron:
            cron.sudo()._trigger()

    def action_process_now(self):
        for job in self.filtered(lambda j: j.state == 'running'):
            job._process_batch()

    def action_pause(self):
        self.filtered(lambda j: j.state == 'running').state = 'paused'

    def action_resume(self):
        self.filtered(lambda j: j.state == 'paused').state = 'running'
        self._trigger()

    def action_cancel(self):
        self.filtered(lambda j: j.state in ('running', 'paused')).state = 'cancelled'

    def action_retry_failed(self):
        self.ensure_one()
        ids = sorted({l.remote_id for l in self.log_ids if l.status in ('failed', 'warning')})
        if not ids:
            raise UserError(_('Nothing to retry.'))
        new = self.copy({'name': _('Retry: %s', self.name), 'user_id': self.env.user.id})
        new._queue(ids)
        return self.config_id._open(new)

    @api.model
    def _cron_process_jobs(self):
        # one job per configuration at a time, in creation order (contacts first, payments last)
        seen = set()
        for job in self.search([('state', '=', 'running')], order='id'):
            if job.config_id.id in seen:
                continue
            seen.add(job.config_id.id)
            try:
                job._process_batch()
            except Exception:  # noqa
                _logger.exception('Migration job %s failed', job.id)
                self.env.cr.rollback()
                self.env.invalidate_all()

    def _process_batch(self):
        self.ensure_one()
        self.env.cr.execute("SELECT id FROM mig14_job WHERE id=%s AND state='running' FOR UPDATE SKIP LOCKED",
                            (self.id,))
        if not self.env.cr.fetchone():
            return
        chunk = json.loads(self.remote_ids or '[]')[self.cursor:self.cursor + self.batch_size]
        mig = self._migrator()
        stats = dict.fromkeys(('success', 'skipped', 'warning', 'failed'), 0)
        logs = []
        for remote_id in chunk:
            try:
                with mig.env.cr.savepoint():
                    status, rec, message = mig.run(self.job_type, remote_id)
                    mig.env.flush_all()
            except Exception as exc:  # noqa
                _logger.info('Odoo 14 %s #%s failed', self.job_type, remote_id, exc_info=True)
                mig.env.invalidate_all()
                mig.reset()
                status, rec, message = 'failed', None, '%s%s' % (exc, where(exc))
            stats[status] += 1
            logs.append({'job_id': self.id, 'remote_id': remote_id, 'status': status, 'message': message,
                         'remote_name': mig.last_name or '#%s' % remote_id,
                         'res_model': rec._name if rec else False, 'res_id': rec.id if rec else False})
        self.env['mig14.log'].sudo().create(logs)
        cursor = self.cursor + len(chunk)
        vals = {'n_%s' % k: self['n_%s' % k] + v for k, v in stats.items()}
        vals['cursor'] = cursor
        if cursor >= self.total:
            vals['state'] = 'done'
        self.sudo().write(vals)
        self.env.cr.commit()
        self._trigger()

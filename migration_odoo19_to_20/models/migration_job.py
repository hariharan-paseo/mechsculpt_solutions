import json
import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .migrator import Migrator

_logger = logging.getLogger(__name__)
CRON_XMLID = 'migration_odoo19_to_20.ir_cron_migration_process'


class MigrationJob(models.Model):
    _name = 'migration.job'
    _description = 'Migration Job'
    _order = 'id desc'

    name = fields.Char(required=True)
    config_id = fields.Many2one('migration.config', required=True, ondelete='cascade')
    company_id = fields.Many2one(related='config_id.company_id', store=True)
    job_type = fields.Selection([
        ('chart_of_accounts', 'Chart of Accounts'),
        ('journals', 'Journals'),
        ('taxes', 'Taxes'),
        ('contacts', 'Contacts'),
        ('products', 'Products'),
        ('employees', 'Employees'),
        ('expense_categories', 'Expense Categories'),
        ('expenses', 'Expenses'),
        ('sales', 'Sales Orders + Deliveries + Invoices'),
        ('purchase', 'Purchase Orders + Receipts + Bills'),
    ], required=True)
    state = fields.Selection([
        ('draft', 'Draft'), ('running', 'Running'), ('paused', 'Paused'),
        ('done', 'Done'), ('cancelled', 'Cancelled'),
    ], default='draft', required=True, copy=False)
    user_id = fields.Many2one('res.users', 'Run as', default=lambda s: s.env.user)
    date_from = fields.Date()
    date_to = fields.Date()
    batch_size = fields.Integer(default=50)
    remote_ids = fields.Text('Odoo 19 IDs to process', copy=False)
    total = fields.Integer(readonly=True)
    cursor = fields.Integer('Processed', readonly=True)
    n_success = fields.Integer('Migrated', readonly=True)
    n_skipped = fields.Integer('Skipped', readonly=True)
    n_warning = fields.Integer('Warnings', readonly=True)
    n_failed = fields.Integer('Failed', readonly=True)
    progress = fields.Float(compute='_compute_progress')
    date_start = fields.Datetime(readonly=True)
    date_end = fields.Datetime(readonly=True)
    last_message = fields.Char(readonly=True)
    log_ids = fields.One2many('migration.log', 'job_id', string='Log')

    @api.depends('cursor', 'total')
    def _compute_progress(self):
        for job in self:
            job.progress = (100.0 * job.cursor / job.total) if job.total else 0.0

    # ------------------------------------------------------------------
    def _trigger_cron(self):
        try:
            self.env.ref(CRON_XMLID).sudo()._trigger()
        except Exception:  # noqa
            _logger.info('Could not trigger migration cron, it will run on schedule.')

    def action_start(self):
        for job in self:
            mig = Migrator(job._run_env(), job.config_id)
            model, domain, order, active_test = mig.remote_domain(job.job_type, job.date_from, job.date_to)
            ids = mig.rc.search(model, domain, order=order, active_test=active_test)
            if not ids:
                raise UserError(_('Nothing to migrate for this selection on Odoo 19.'))
            job.write({
                'remote_ids': json.dumps(ids), 'total': len(ids), 'cursor': 0,
                'n_success': 0, 'n_skipped': 0, 'n_warning': 0, 'n_failed': 0,
                'state': 'running', 'date_start': fields.Datetime.now(), 'date_end': False,
                'last_message': _('Queued: %s records found on Odoo 19.', len(ids)),
            })
        self._trigger_cron()

    def action_pause(self):
        self.filtered(lambda j: j.state == 'running').write({'state': 'paused'})

    def action_resume(self):
        self.filtered(lambda j: j.state == 'paused').write({'state': 'running'})
        self._trigger_cron()

    def action_cancel(self):
        self.filtered(lambda j: j.state in ('running', 'paused')).write(
            {'state': 'cancelled', 'date_end': fields.Datetime.now()})

    def action_process_now(self):
        """Process one batch immediately (the cron does the same in background)."""
        for job in self:
            if job.state == 'running':
                job._process_batch()
        return True

    def action_retry_failed(self):
        self.ensure_one()
        ids = sorted({l.remote_id for l in self.log_ids if l.status in ('failed', 'warning') and l.remote_id})
        if not ids:
            raise UserError(_('There is nothing to retry.'))
        new = self.copy({'name': _('Retry: %s', self.name)})
        new.write({
            'remote_ids': json.dumps(ids), 'total': len(ids), 'cursor': 0, 'state': 'running',
            'date_start': fields.Datetime.now(), 'user_id': self.env.user.id,
        })
        self._trigger_cron()
        return {'type': 'ir.actions.act_window', 'res_model': 'migration.job',
                'res_id': new.id, 'view_mode': 'form'}

    def action_view_logs(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Log'), 'res_model': 'migration.log',
                'view_mode': 'list,form', 'domain': [('job_id', '=', self.id)]}

    # ------------------------------------------------------------------
    def _run_env(self):
        """Run as the user who started the job (current Odoo 20 login), in the target company."""
        self.ensure_one()
        ctx = dict(self.env.context, allowed_company_ids=[self.company_id.id],
                   tracking_disable=True, mail_create_nolog=True, mail_create_nosubscribe=True,
                   mail_notrack=True, no_vat_validation=True)
        return self.env(user=(self.user_id or self.env.user).id, context=ctx)

    @api.model
    def _cron_process_jobs(self):
        for job in self.search([('state', '=', 'running')], order='id'):
            try:
                job._process_batch()
            except Exception:  # noqa
                _logger.exception('Migration job %s failed unexpectedly', job.id)
                self.env.cr.rollback()
                self.env.invalidate_all()
                job.sudo().write({'last_message': _('Unexpected error, see server log. Will retry.')})
                self.env.cr.commit()

    def _process_batch(self):
        self.ensure_one()
        cr = self.env.cr
        cr.execute("SELECT id FROM migration_job WHERE id=%s AND state='running' "
                   "FOR UPDATE SKIP LOCKED", (self.id,))
        if not cr.fetchone():
            return False
        ids = json.loads(self.remote_ids or '[]')
        chunk = ids[self.cursor:self.cursor + (self.batch_size or 50)]
        env = self._run_env()
        mig = Migrator(env, self.config_id.with_env(env))
        stats = {'success': 0, 'skipped': 0, 'warning': 0, 'failed': 0}
        logs = []
        for remote_id in chunk:
            try:
                with env.cr.savepoint():
                    status, rec, msg = mig.migrate_one(self.job_type, remote_id)
            except Exception as exc:  # noqa
                mig.reset()
                status, rec = 'failed', None
                msg = (getattr(exc, 'args', None) and str(exc.args[0])) or repr(exc)
                _logger.info('Migration of %s %s failed: %s', self.job_type, remote_id, msg)
            stats[status] += 1
            logs.append({
                'job_id': self.id,
                'remote_model': mig.remote_model(self.job_type),
                'remote_id': remote_id,
                'remote_name': mig.last_name or '#%s' % remote_id,
                'status': status,
                'message': msg,
                'res_model': rec._name if rec else False,
                'res_id': rec.id if rec else False,
            })
        self.env['migration.log'].sudo().create(logs)
        cursor = self.cursor + len(chunk)
        vals = {
            'cursor': cursor,
            'n_success': self.n_success + stats['success'],
            'n_skipped': self.n_skipped + stats['skipped'],
            'n_warning': self.n_warning + stats['warning'],
            'n_failed': self.n_failed + stats['failed'],
        }
        finished = cursor >= self.total
        if finished:
            vals.update(state='done', date_end=fields.Datetime.now(),
                        last_message=_('Finished: %(ok)s migrated, %(sk)s skipped, %(w)s warnings, %(f)s failed.',
                                       ok=vals['n_success'], sk=vals['n_skipped'],
                                       w=vals['n_warning'], f=vals['n_failed']))
        else:
            vals['last_message'] = _('Processed %(c)s of %(t)s records...', c=cursor, t=self.total)
        self.sudo().write(vals)
        cr.commit()
        if not finished:
            self._trigger_cron()
        return True

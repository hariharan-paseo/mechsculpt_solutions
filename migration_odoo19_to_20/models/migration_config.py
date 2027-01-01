from dateutil.relativedelta import relativedelta
from odoo import _, api, fields, models
from odoo.exceptions import UserError
from .client import RemoteClient


class MigrationRemoteCompany(models.Model):
    _name = 'migration.remote.company'
    _description = 'Odoo 19 Company'

    config_id = fields.Many2one('migration.config', required=True, ondelete='cascade')
    remote_id = fields.Integer(required=True)
    name = fields.Char(required=True)


def _month_start():
    return fields.Date.today().replace(day=1)


class MigrationConfig(models.Model):
    _name = 'migration.config'
    _description = 'Odoo 19 Migration'
    _order = 'id desc'

    name = fields.Char(required=True, default='Odoo 19 Migration')
    # --- source (Odoo 19) ---
    url = fields.Char('Odoo 19 URL', required=True, help='e.g. https://mycompany.odoo.com')
    database = fields.Char('Odoo 19 Database', required=True)
    username = fields.Char('Odoo 19 User', help='Login of the user that owns the API key (used to verify the key).')
    api_key = fields.Char('API Key', required=True,
                          help='Odoo 19: My Profile > Account Security > New API Key.')
    state = fields.Selection([('draft', 'Not connected'), ('connected', 'Connected')],
                             default='draft', readonly=True, copy=False)
    # --- company mapping ---
    company_id = fields.Many2one('res.company', 'Odoo 20 Company', required=True,
                                 default=lambda self: self.env.company)
    remote_company_ids = fields.One2many('migration.remote.company', 'config_id')
    remote_company_id = fields.Many2one('migration.remote.company', 'Odoo 19 Company',
                                        domain="[('config_id', '=', id)]")
    # --- filters / options ---
    date_from = fields.Date('Records From', default=lambda self: _month_start())
    date_to = fields.Date('Records To', default=lambda s: _month_start() + relativedelta(months=1, days=-1))
    partner_scope = fields.Selection([
        ('customers', 'Customers only'),
        ('all', 'All contacts'),
    ], 'Contacts to migrate', default='customers', required=True)
    create_missing = fields.Boolean('Auto-create missing customers / products', default=True,
                                    help='While migrating orders, create any customer or product '
                                         'that cannot be found in Odoo 20.')
    batch_size = fields.Integer('Batch size', default=50, required=True)
    copy_attachments = fields.Boolean('Copy attachments', default=True,
                                      help='Copy files attached to sale orders, deliveries and invoices '
                                           '(including the invoice PDF).')
    fix_posted_tax = fields.Boolean(
        'Correct posted invoices / bills to match Odoo 19',
        help='On a re-run: reset to draft, apply the Odoo 19 taxes, post again and reconcile the payments again.')
    attachment_max_mb = fields.Integer('Max file size (MB)', default=10)
    extra_order_fields = fields.Char('Extra sale order fields',
                                     help='Technical names, comma separated (e.g. x_job_number). Copied from the Odoo 19 sale order if the field exists on both sides.')
    extra_invoice_fields = fields.Char('Extra invoice fields',
                                       help='Technical names, comma separated (e.g. x_job_number). Copied from the Odoo 19 invoice if the field exists on both sides.')
    job_ids = fields.One2many('migration.job', 'config_id', string='Jobs')
    job_count = fields.Integer(compute='_compute_job_count')

    @api.depends('job_ids')
    def _compute_job_count(self):
        for rec in self:
            rec.job_count = len(rec.job_ids)

    # ------------------------------------------------------------------
    def _client(self, with_company=False):
        self.ensure_one()
        cid = self.remote_company_id.remote_id if with_company else None
        return RemoteClient(self.url, self.database, self.api_key, cid)

    def action_test_connection(self):
        self.ensure_one()
        client = self._client()
        companies = client.call('res.company', 'search_read', domain=[], fields=['name'])
        user_rec = None
        if self.username:
            try:
                users = client.call('res.users', 'search_read', domain=[('login', '=', self.username)],
                                    fields=['login', 'company_ids'], limit=1)
                user_rec = users[0] if users else None
            except UserError:
                pass
            if user_rec and user_rec.get('company_ids'):
                allowed = set(user_rec['company_ids'])
                companies = [c for c in companies if c['id'] in allowed]
        existing = {c.remote_id: c for c in self.remote_company_ids}
        seen = set()
        for comp in companies:
            seen.add(comp['id'])
            if comp['id'] in existing:
                existing[comp['id']].name = comp['name']
            else:
                self.env['migration.remote.company'].create({
                    'config_id': self.id, 'remote_id': comp['id'], 'name': comp['name']})
        for rid_, rec in existing.items():
            if rid_ not in seen:
                rec.unlink()
        if len(companies) == 1 or not self.remote_company_id:
            self.remote_company_id = self.remote_company_ids[:1]
        warn = ''
        if self.username and not user_rec:
            warn = _(' (warning: user %s not found in Odoo 19)', self.username)
        self.state = 'connected'
        version = client.version()
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {
                'title': _('Connected'),
                'message': _('Odoo 19 %(v)s reachable, %(n)s company(ies) found.%(w)s',
                             v=version, n=len(companies), w=warn),
                'type': 'success', 'sticky': False,
                'next': {'type': 'ir.actions.client', 'tag': 'reload'},
            },
        }

    # --- month navigation -------------------------------------------------
    def action_next_month(self):
        for rec in self:
            base = (rec.date_to or fields.Date.today()).replace(day=1)
            start = base + relativedelta(months=1)
            rec.date_from, rec.date_to = start, start + relativedelta(months=1, days=-1)

    def action_prev_month(self):
        for rec in self:
            base = (rec.date_from or fields.Date.today()).replace(day=1)
            start = base - relativedelta(months=1)
            rec.date_from, rec.date_to = start, start + relativedelta(months=1, days=-1)

    # --- start jobs -------------------------------------------------------
    def _start_job(self, job_type):
        self.ensure_one()
        if self.state != 'connected' or not self.remote_company_id:
            raise UserError(_('Please test the connection and select the Odoo 19 company first.'))
        if job_type in ('sales', 'expenses', 'purchase') and not (self.date_from and self.date_to):
            raise UserError(_('Please set the date range.'))
        label = dict(self.env['migration.job']._fields['job_type'].selection)[job_type]
        job = self.env['migration.job'].create({
            'name': '%s - %s - %s' % (label, self.company_id.name, fields.Datetime.now().strftime('%Y-%m-%d %H:%M')),
            'config_id': self.id,
            'job_type': job_type,
            'date_from': self.date_from,
            'date_to': self.date_to,
            'batch_size': max(1, self.batch_size or 50),
            'user_id': self.env.user.id,
        })
        job.action_start()
        return {
            'type': 'ir.actions.act_window', 'res_model': 'migration.job',
            'res_id': job.id, 'view_mode': 'form', 'target': 'current',
        }

    def action_migrate_chart_of_accounts(self):
        return self._start_job('chart_of_accounts')

    def action_migrate_journals(self):
        return self._start_job('journals')

    def action_migrate_taxes(self):
        return self._start_job('taxes')

    def action_migrate_contacts(self):
        return self._start_job('contacts')

    def action_migrate_products(self):
        return self._start_job('products')

    def action_migrate_employees(self):
        return self._start_job('employees')

    def action_migrate_expense_categories(self):
        return self._start_job('expense_categories')

    def action_migrate_expenses(self):
        return self._start_job('expenses')

    def action_migrate_sales(self):
        return self._start_job('sales')

    def action_migrate_purchase(self):
        return self._start_job('purchase')

    def action_view_jobs(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('Jobs'), 'res_model': 'migration.job',
            'view_mode': 'list,form', 'domain': [('config_id', '=', self.id)],
        }

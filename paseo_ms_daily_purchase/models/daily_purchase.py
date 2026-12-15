# -*- coding: utf-8 -*-
from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

APPROVER_PARAM = 'paseo_ms_daily_purchase.approver_id'
ADMIN_GROUP = 'paseo_ms_daily_purchase.group_daily_purchase_admin'

# Fields that can no longer be changed once the daily purchase is approved.
LOCKED_FIELDS = {
    'name', 'date', 'employee_id', 'approver_id', 'company_id', 'purchase_line_ids',
}
# Fields only a Daily Purchase Administrator may set (through the buttons).
ADMIN_ONLY_FIELDS = {'status', 'approved_by_id', 'approved_date'}


def _approver_domain(model):
    """Approver must be a Daily Purchase Administrator."""
    group = model.env.ref(ADMIN_GROUP, raise_if_not_found=False)
    return [('all_group_ids', 'in', [group.id if group else 0])]


class DailyPurchase(models.Model):
    _name = 'daily.purchase'
    _description = 'Daily Purchase'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'date desc, id desc'

    name = fields.Char(
        string='Reference',
        required=True,
        copy=False,
        readonly=True,
        default='New',
    )
    date = fields.Date(
        string='Date',
        required=True,
        default=fields.Date.context_today,
        tracking=True,
    )
    user_id = fields.Many2one(
        'res.users',
        string='Created By',
        default=lambda self: self.env.user,
        readonly=True,
        copy=False,
    )
    employee_id = fields.Many2one(
        'hr.employee',
        string='Prepared by',
        tracking=True,
    )
    approver_id = fields.Many2one(
        'res.users',
        string='Approver',
        default=lambda self: self._default_approver_id(),
        domain=lambda self: _approver_domain(self),
        tracking=True,
        help="Daily Purchase Administrator expected to approve this daily purchase. "
             "Pre-filled from Daily Purchase > Configuration > Settings. "
             "When set, only this user can approve.",
    )
    approved_by_id = fields.Many2one(
        'res.users',
        string='Approved By',
        readonly=True,
        copy=False,
        tracking=True,
    )
    approved_date = fields.Datetime(
        string='Approved On',
        readonly=True,
        copy=False,
    )
    company_id = fields.Many2one(
        'res.company',
        string='Company',
        required=True,
        readonly=True,
        index=True,
        default=lambda self: self.env.company,
    )
    status = fields.Selection(
        [('draft', 'Draft'), ('approved', 'Approved')],
        string='Status',
        default='draft',
        required=True,
        copy=False,
        tracking=True,
    )
    purchase_line_ids = fields.One2many(
        'daily.purchase.line',
        'daily_purchase_id',
        string='Purchase Lines',
        copy=True,
    )

    @api.model
    def _default_approver_id(self):
        """Approver configured in Settings, if it still points to a live user.

        Odoo 20 dropped ir.config_parameter.get_param/set_param in favour of
        the typed getters. res.config.settings stores a many2one through
        set_int, so the matching reader is get_int.
        """
        user_id = self.env['ir.config_parameter'].sudo().get_int(APPROVER_PARAM)
        if not user_id:
            return False
        return self.env['res.users'].browse(user_id).exists().id

    def _is_admin(self):
        return self.env.su or self.env.user.has_group(ADMIN_GROUP)

    # ------------------------------------------------------------------
    # Constraints
    # ------------------------------------------------------------------
    @api.constrains('approver_id')
    def _check_approver_id(self):
        for rec in self:
            if rec.approver_id and not rec.approver_id.sudo().has_group(ADMIN_GROUP):
                raise ValidationError(_(
                    "%(user)s is not a Daily Purchase Administrator and cannot be "
                    "set as Approver.", user=rec.approver_id.display_name,
                ))

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        if not self._is_admin():
            for vals in vals_list:
                if vals.get('status', 'draft') != 'draft' or ADMIN_ONLY_FIELDS.intersection(
                    k for k in vals if k != 'status'
                ):
                    raise AccessError(_(
                        "Only a Daily Purchase Administrator can create an approved "
                        "daily purchase."
                    ))
        for vals in vals_list:
            if vals.get('name', 'New') == 'New':
                vals['name'] = self._next_reference(vals)
        return super().create(vals_list)

    @api.model
    def _next_reference(self, vals):
        """DP-<COMPANY PREFIX>-<YY>-<5-digit running number per company>.

        The year follows the document date, not "now".
        """
        company = self.env['res.company'].browse(
            vals.get('company_id') or self.env.company.id
        )
        prefix = (company.daily_purchase_prefix or '').strip().upper()
        if not prefix:
            raise UserError(_(
                "Set the Daily Purchase Prefix on company %(company)s "
                "(Settings > Companies) before creating a daily purchase.",
                company=company.name,
            ))
        doc_date = fields.Date.to_date(vals.get('date')) or fields.Date.context_today(self)
        number = company._get_daily_purchase_sequence().next_by_id()
        return 'DP-%s-%s-%s' % (prefix, doc_date.strftime('%y'), number)

    def write(self, vals):
        if ADMIN_ONLY_FIELDS.intersection(vals) and not self._is_admin():
            raise AccessError(_(
                "Only a Daily Purchase Administrator can approve or reset a daily "
                "purchase. Use the Approve / Set to Draft buttons."
            ))
        if LOCKED_FIELDS.intersection(vals):
            locked = self.filtered(lambda rec: rec.status == 'approved')
            if locked:
                raise UserError(_(
                    "Approved daily purchases cannot be modified: %(refs)s\n"
                    "Set them back to Draft first.",
                    refs=', '.join(locked.mapped('name')),
                ))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_approved(self):
        approved = self.filtered(lambda rec: rec.status == 'approved')
        if approved:
            raise UserError(_(
                "Approved daily purchases cannot be deleted: %(refs)s\n"
                "Set them back to Draft first.",
                refs=', '.join(approved.mapped('name')),
            ))

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def action_approve(self):
        if not self._is_admin():
            raise AccessError(_(
                "Only a Daily Purchase Administrator can approve a daily purchase."
            ))
        to_approve = self.filtered(lambda rec: rec.status == 'draft')
        for rec in to_approve:
            if rec.approver_id and rec.approver_id != self.env.user:
                raise UserError(_(
                    "%(ref)s can only be approved by %(user)s.",
                    ref=rec.name, user=rec.approver_id.display_name,
                ))
            if not rec.employee_id:
                raise UserError(_(
                    "Set 'Prepared by' on %(ref)s before approving.", ref=rec.name,
                ))
            if not rec.purchase_line_ids:
                raise UserError(_(
                    "%(ref)s has no purchase lines to approve.", ref=rec.name,
                ))
        to_approve.write({
            'status': 'approved',
            'approved_by_id': self.env.user.id,
            'approved_date': fields.Datetime.now(),
        })
        return True

    def action_set_to_draft(self):
        if not self._is_admin():
            raise AccessError(_(
                "Only a Daily Purchase Administrator can reset a daily purchase "
                "back to draft."
            ))
        self.filtered(lambda rec: rec.status == 'approved').write({
            'status': 'draft',
            'approved_by_id': False,
            'approved_date': False,
        })
        return True

    def action_print_report(self):
        return self.env.ref(
            'paseo_ms_daily_purchase.action_report_daily_purchase'
        ).report_action(self)

    def action_print_job_report(self):
        for rec in self:
            if not rec.purchase_line_ids:
                raise UserError(_(
                    "%(ref)s has no purchase lines to print.", ref=rec.name,
                ))
        return self.env.ref(
            'paseo_ms_daily_purchase.action_report_daily_purchase_job'
        ).report_action(self)

    def _get_job_line_groups(self):
        """Lines grouped by job number (Project No), in order of first use.

        Returns [(analytic_account, lines), ...]. One group = one printout in
        the Job Number Report.
        """
        self.ensure_one()
        groups = []
        for job in self.purchase_line_ids.mapped('analytic_account_id'):
            groups.append((
                job,
                self.purchase_line_ids.filtered(
                    lambda line, job=job: line.analytic_account_id == job
                ),
            ))
        return groups

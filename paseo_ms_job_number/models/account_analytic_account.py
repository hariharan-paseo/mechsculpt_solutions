# -*- coding: utf-8 -*-
from odoo import models, fields, api, _

MANAGER_GROUP = 'paseo_ms_job_number.group_job_number_manager'


class AccountAnalyticAccount(models.Model):
    _inherit = 'account.analytic.account'

    state = fields.Selection(
        [
            ('draft', 'In use'),
            ('done', 'Done'),
            ('cancel','Cancel'),
        ], default="draft", string="state", copy=False)

    # No company check: the locations are shared by the job numbers of every
    # company.
    job_number_type = fields.Many2one(
        'hr.work.location', string='Job Number Type', tracking=True,
        ondelete='restrict', index='btree_not_null',
        default=lambda self: self._default_job_number_type())

    user_id = fields.Many2one(
        'res.users', string='Responsible', copy=False,
        index='btree_not_null',
        default=lambda self: self.env.user,
        help="User in charge of this job number. Users with the 'Own "
             "Documents' Job Number access only see the job numbers they are "
             "responsible for (or created).",
    )

    @api.model
    def _default_job_number_type(self):
        """Onsite; also applies to job numbers created from a sales order."""
        return self.env.ref('paseo_ms_job_number.work_location_onsite', raise_if_not_found=False)

    def action_set_done(self):
        self.write({'state': 'done'})

    def action_set_in_use(self):
        self.write({'state': 'draft'})

    def action_set_in_cancel(self):
            self.write({'state': 'cancel'})    

    @api.model
    def _job_number_plan_ids(self, companies=None):
        """Ids of the job number plans, of ``companies`` if given.

        Looked up as superuser and used as ``('plan_id', 'in', ids)``: a
        search on ``plan_id.is_job_number_plan`` needs read access to
        analytic plans, which only accounting users have, and the Job Number
        app must also work for users without accounting rights.
        """
        domain = [('is_job_number_plan', '=', True)]
        if companies is not None:
            domain.append(('company_id', 'in', companies.ids))
        return self.env['account.analytic.plan'].sudo().search(domain).ids

    @api.model
    def _job_number_own_domain(self):
        """Extra domain for users with the 'Own Documents' level, [] for
        administrators.

        Accounting gives every internal user read access to every analytic
        account, so the access rules alone cannot hide the job numbers of
        other users: the Job Number app applies this domain explicitly.
        """
        if self.env.user.has_group(MANAGER_GROUP):
            return []
        return ['|', ('user_id', '=', self.env.uid), ('create_uid', '=', self.env.uid)]

    @api.model
    def action_open_job_numbers(self):
        """Job Number > Job Numbers: every job number for administrators,
        only their own ones for 'Own Documents' users."""
        action = self.env['ir.actions.act_window']._for_xml_id(
            'paseo_ms_job_number.action_job_number_analytic_account')
        action['domain'] = [('plan_id', 'in', self._job_number_plan_ids())] + self._job_number_own_domain()
        return action

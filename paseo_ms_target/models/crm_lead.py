import logging
from datetime import timedelta

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.fields import Domain
from odoo.tools import SQL, format_date, formataddr, html2plaintext
from odoo.tools.mail import email_normalize_all, is_html_empty

_logger = logging.getLogger(__name__)

RFQ_SEQUENCE_CODE = 'crm.lead.rfq'
DEFAULT_RFQ_DEADLINE_DAYS = 7          # was 30 before 20.0.1.15.0 (MechSculpt hand-off of 7 Dec 2026)

# Internal approval of an RFQ (mobile app tabs Submitted / Approved / Rejected).
# Rejected is NOT lost: the approver sends it back, the record stays active and editable.
RFQ_APPROVAL_STATES = [
    ('submitted', 'Submitted'),
    ('approved', 'Approved'),
    ('rejected', 'Rejected'),
]
# What the mobile app shows as the RFQ stage (one tab each), most advanced first:
#   lost       -> Odoo lost (archived + lost reason)
#   sale_order -> a confirmed sales order (or a won stage)
#   quoted     -> a quotation exists (draft or sent; cancelled ones don't count)
#   rejected / approved / submitted -> the internal approval above
RFQ_APP_STAGES = [
    ('submitted', 'Submitted'),
    ('approved', 'Approved'),
    ('rejected', 'Rejected'),
    ('lost', 'Lost'),
    ('quoted', 'Quoted'),
    ('sale_order', 'Sale order'),
]
class CrmStage(models.Model):
    _inherit = 'crm.stage'

    is_qualified_stage = fields.Boolean(
        string="Qualified Stage",
        help="If checked, leads will be moved to this stage when creating a Quotation"
    )

class ResCompany(models.Model):
    _inherit = 'res.company'

    rfq_prefix = fields.Char(
        string="RFQ Prefix",
        size=4,
        help="Company-specific prefix (up to 4 characters) used in RFQ numbers, e.g. HMIN.",
    )
    rfq_deadline_days = fields.Integer(
        string="RFQ Deadline (Days)",
        default=DEFAULT_RFQ_DEADLINE_DAYS,
        help="The RFQ deadline of a new opportunity is its creation date plus this many days.",
    )
    rfq_approver_id = fields.Many2one(
        'res.users', string="RFQ Approver",
        domain="[('share', '=', False)]",
        help="Approves or rejects RFQs submitted from the mobile app or renewed after being lost, "
             "and is copied (Cc) on RFQ e-mails. Sales Administrators can always approve too.",
    )

    @api.constrains('rfq_deadline_days')
    def _check_rfq_deadline_days(self):
        for company in self:
            if company.rfq_deadline_days < 1:
                raise ValidationError(_("The RFQ deadline must be at least 1 day."))

    @api.model_create_multi
    def create(self, vals_list):
        companies = super().create(vals_list)
        for company in companies:
            company._paseo_rfq_sequence()
        return companies

    def _paseo_rfq_next_number(self):
        """Next free RFQ counter of the company: highest number already used on its
        opportunities (archived ones included) + 1."""
        self.ensure_one()
        self.env.cr.execute(SQL(
            r"""SELECT MAX(substring(rfq_sequence FROM '(\d+)$')::bigint)
                  FROM crm_lead
                 WHERE company_id = %s AND rfq_sequence ~ '\d+$'""", self.id))
        return (self.env.cr.fetchone()[0] or 0) + 1

    def _paseo_rfq_sequence(self):
        """The company's own RFQ sequence (created on first use)."""
        self.ensure_one()
        Sequence = self.env['ir.sequence'].sudo()
        sequence = Sequence.search([('code', '=', RFQ_SEQUENCE_CODE), ('company_id', '=', self.id)], limit=1)
        if not sequence:
            sequence = Sequence.create({
                'name': _("CRM Lead RFQ Number - %s", self.name),
                'code': RFQ_SEQUENCE_CODE,
                'prefix': False,
                'padding': 5,
                'number_increment': 1,
                'number_next': self._paseo_rfq_next_number(),
                'company_id': self.id,
            })
        return sequence

class CrmLead(models.Model):
    _inherit = 'crm.lead'

    sales_employee_id = fields.Many2one(
        'hr.employee', string='Sales Person',
        compute='_compute_sales_employee_id', store=True, readonly=False,
        index='btree_not_null', tracking=True,
        domain="[('is_crm_salesperson', '=', True), ('company_id', '=?', company_id)]",
        help='Employee responsible for this lead. Filled automatically from the '
             'Salesperson (user) and used by the CRM dashboard.',
    )

    lost_reason_banner = fields.Html(string="Lost Reason Banner",sanitize=False)
    lost_reason_text = fields.Char(string="Lost Reason Text",)
    product_id = fields.Many2one('product.product',string='Product Name')
    rfq_sequence  = fields.Char(
        string="RFQ Number",
        readonly=True,
        copy=False,
        index=True,
        default=lambda self: _('New')
    )

    is_sale_confirmed = fields.Boolean(
        string="Sale Confirmed",
        compute='_compute_is_sale_confirmed', store=True,
        help="True when at least one sales order of this opportunity is confirmed (state Sales Order).",
    )

    # ---- internal approval (Submitted / Approved / Rejected) ---------------------------
    # Opportunities created in Odoo are approved by default; the mobile app creates them
    # as "submitted" and the RFQ approver approves or rejects them.
    rfq_approval_state = fields.Selection(
        RFQ_APPROVAL_STATES, string="RFQ Approval", default='approved', required=True,
        index=True, copy=False, tracking=True,
        help="Submitted: waiting for the RFQ approver. Rejected: sent back to the employee, who can "
             "fix it and resubmit (the opportunity stays open; this is not Lost).")
    rfq_approved_by_id = fields.Many2one('res.users', string="Approved By", readonly=True, copy=False)
    rfq_approved_on = fields.Datetime(string="Approved On", readonly=True, copy=False)
    rfq_rejected_by_id = fields.Many2one('res.users', string="Rejected By", readonly=True, copy=False)
    rfq_rejected_by_team = fields.Char(string="Rejected By (Team)", readonly=True, copy=False,
                                       help="Department of the approver when the RFQ was rejected.")
    rfq_rejected_on = fields.Datetime(string="Rejected On", readonly=True, copy=False)
    rfq_rejection_reason = fields.Text(string="Rejection Reason", readonly=True, copy=False)
    rfq_submitted_on = fields.Datetime(string="Submitted On", readonly=True, copy=False,
                                       help="Last time the RFQ was submitted (or resubmitted) for approval.")
    rfq_resubmit_count = fields.Integer(string="Resubmitted", readonly=True, copy=False)
    rfq_approver_id = fields.Many2one('res.users', string="RFQ Approver",
                                      compute='_compute_rfq_approver_id')
    rfq_can_decide = fields.Boolean(compute='_compute_rfq_approver_id',
                                    help="The current user may approve / reject this RFQ.")

    # ---- stage shown in the mobile app (one tab per value) ------------------------------
    rfq_app_stage = fields.Selection(
        RFQ_APP_STAGES, string="App Stage", compute='_compute_rfq_app_stage', store=True, index=True,
        help="Lost, Sale order (confirmed sales order), Quoted (a quotation exists), else the "
             "RFQ approval: Rejected, Approved or Submitted.")

    rfq_renewed_on = fields.Datetime(string="Renewed On", readonly=True, copy=False,
                                     help="Last time a lost RFQ was renewed.")

    # ---- attachments page ------------------------------------------------------------
    paseo_attachment_ids = fields.One2many(
        'ir.attachment', 'res_id', string="Attachments", copy=False,
        domain=[('res_model', '=', 'crm.lead'), ('res_field', '=', False)])
    paseo_new_attachment_ids = fields.Many2many(
        'ir.attachment', string="Add Files",
        compute='_compute_paseo_new_attachment_ids', inverse='_inverse_paseo_new_attachment_ids')

    def _compute_paseo_new_attachment_ids(self):
        # upload box only: saved files are listed in paseo_attachment_ids
        self.paseo_new_attachment_ids = False

    def _inverse_paseo_new_attachment_ids(self):
        for lead in self:
            lead.paseo_new_attachment_ids.write({'res_model': lead._name, 'res_id': lead.id})
            lead.invalidate_recordset(['paseo_attachment_ids', 'paseo_new_attachment_ids'])

    @api.depends('order_ids', 'order_ids.state')
    def _compute_is_sale_confirmed(self):
        for lead in self:
            lead.is_sale_confirmed = any(order.state == 'sale' for order in lead.order_ids)

    @api.depends('active', 'is_sale_confirmed', 'stage_id.is_won', 'order_ids.state', 'rfq_approval_state',
                 'rfq_renewed_on')
    def _compute_rfq_app_stage(self):
        for lead in self:
            if not lead.active:
                lead.rfq_app_stage = 'lost'
            elif lead.is_sale_confirmed or lead.stage_id.is_won:
                lead.rfq_app_stage = 'sale_order'
            elif any(order.state in ('draft', 'sent') for order in lead.order_ids) and not (
                    # a renewed RFQ waits for approval again, whatever was quoted before
                    lead.rfq_renewed_on and lead.rfq_approval_state != 'approved'):
                lead.rfq_app_stage = 'quoted'
            else:
                lead.rfq_app_stage = lead.rfq_approval_state or 'approved'

    @api.depends('company_id')
    @api.depends_context('uid')
    def _compute_rfq_approver_id(self):
        is_manager = self.env.user.has_group('sales_team.group_sale_manager')
        for lead in self:
            company = lead.company_id or self.env.company
            approver = company.sudo().rfq_approver_id
            lead.rfq_approver_id = approver
            lead.rfq_can_decide = bool(is_manager or (approver and approver == self.env.user))

    @api.model_create_multi
    def create(self, vals_list):
        today = fields.Date.context_today(self)
        for vals in vals_list:
            company = self.env['res.company'].browse(
                vals.get('company_id') or self.env.company.id
            )
            if vals.get('rfq_sequence', _("New")) == _("New"):
                # each company has its own counter
                sequence = company._paseo_rfq_sequence().next_by_id()
                if sequence:
                    prefix = company.rfq_prefix or 'XX'
                    year = today.strftime('%y')
                    vals['rfq_sequence'] = f"RFQ-{prefix.upper()}-{year}-{sequence}"

            # RFQ deadline = creation date + the company's "RFQ Deadline (Days)"
            if not vals.get('date_deadline'):
                days = company.sudo().rfq_deadline_days or DEFAULT_RFQ_DEADLINE_DAYS
                vals['date_deadline'] = today + timedelta(days=days)

        return super().create(vals_list)

    def get_lost_reason_banner(self, lost_feedback):
        for lead in self:
            # each lead its own reason (several leads can be marked lost at once)
            reason = lead.lost_reason_id.name or (
                False if is_html_empty(lost_feedback) else html2plaintext(lost_feedback).strip())
            if reason:
                lead.lost_reason_text = reason
                # the reason is escaped: the banner field is not sanitized
                lead.lost_reason_banner = Markup(
                    '<div class="alert alert-danger py-1 px-3 mb-2" role="alert" '
                    'style="font-size: 13px; border-radius: 4px;"><strong>%s</strong> %s</div>'
                ) % (_('Lost Reason:'), reason)
            else:
                lead.lost_reason_text = False
                lead.lost_reason_banner = False


    @api.depends('user_id', 'company_id')
    def _compute_sales_employee_id(self):
        Employee = self.env['hr.employee']
        for lead in self:
            current = lead.sales_employee_id
            if current and lead.user_id and current.sudo().user_id == lead.user_id:
                continue
            lead.sales_employee_id = Employee._paseo_get_employee_for_user(lead.user_id, lead.company_id)

    @api.onchange('sales_employee_id')
    def _onchange_sales_employee_id(self):
        for lead in self:
            user = lead.sales_employee_id.sudo().user_id
            if user and user != lead.user_id:
                lead.user_id = user

    def _paseo_check_can_quote(self):
        if self.type == 'opportunity' and self.rfq_approval_state != 'approved':
            raise UserError(_("A quotation can be created only after the RFQ is approved."))

    def action_new_quotation(self):
        self._paseo_check_can_quote()
        return super().action_new_quotation()

    def action_sale_quotations_new(self):
        self._paseo_check_can_quote()
        # Move to Qualified stage first
        self._move_to_qualified_stage()
        if not self.partner_id:
            return self.env["ir.actions.actions"]._for_xml_id("sale_crm.crm_quotation_partner_action")
        else:
            return self.action_new_quotation()

    def _prepare_opportunity_quotation_context(self):
        """ Prepares the context for a new quotation (sale.order) by sharing the values of common fields """
        self.ensure_one()
        quotation_context = {
            'active_test': True,  # In case the context has active_test, we don't want to fetch archived default values.
            'default_product_id': self.product_id.id,
            'default_opportunity_id': self.id,
            'default_partner_id': self.partner_id.id,
            'default_campaign_id': self.campaign_id.id,
            'default_medium_id': self.medium_id.id,
            'default_origin': self.name,
            'default_source_id': self.source_id.id,
            'default_utm_reference': f'{self.utm_reference._name},{self.utm_reference.id}' if self.utm_reference else False,
            'default_company_id': self.company_id.id or self.env.company.id,
            'default_tag_ids': [(6, 0, self.tag_ids.ids)]
        }
        if self.team_id:
            quotation_context['default_team_id'] = self.team_id.id
        if self.user_id:
            quotation_context['default_user_id'] = self.user_id.id
        return quotation_context

    def _move_to_qualified_stage(self, force=False):
        """Move the leads forward to the Qualified stage of their team (never out of a
        won stage; never backwards unless ``force`` is set, e.g. when reviving a lost one)."""
        Stage = self.env['crm.stage']
        for lead in self:
            # stages of the record's team first, then the stages shared by every team
            qualified_stage = Stage.search(
                Stage._get_visible_stages_domain(lead.team_id.ids) & Domain('is_qualified_stage', '=', True))
            qualified_stage = (qualified_stage.filtered(lambda stage: lead.team_id in stage.team_ids) or qualified_stage)[:1]
            if not qualified_stage or lead.stage_id == qualified_stage or lead.stage_id.is_won:
                continue
            if not force and lead.stage_id and lead.stage_id.sequence > qualified_stage.sequence:
                continue
            lead.stage_id = qualified_stage

    # ------------------------------------------------------------------
    # RFQ status e-mails
    # ------------------------------------------------------------------
    def _paseo_rfq_creator_email(self):
        """E-mail address of the person who created the opportunity.
        jwt_provider2 overrides it for opportunities submitted from the mobile app."""
        self.ensure_one()
        user = self.sudo().create_uid
        return user.email_formatted if user.email else False

    def _paseo_rfq_status_mail(self, email_to, old_status, new_status, intro, details=None, email_cc=False):
        """Queue an e-mail that highlights the status change ``old_status`` -> ``new_status``."""
        self.ensure_one()
        lead = self.sudo()
        number = lead.rfq_sequence or lead.name
        badge = Markup('<span style="display:inline-block;padding:4px 12px;border-radius:12px;'
                       'color:#ffffff;font-weight:bold;background-color:%s;">%s</span>')
        colors = {'Submitted': '#16A34A', 'Approved': '#2563EB', 'Rejected': '#DC2626', 'Lost': '#6B7280'}
        labels = dict(RFQ_APP_STAGES)
        rows = [(_("RFQ Number"), number), (_("Opportunity"), lead.name),
                (_("Customer"), lead.partner_id.display_name)] + (details or [])
        table = Markup('').join(
            Markup('<tr><td style="padding:2px 12px 2px 0;color:#666666;">%s</td><td>%s</td></tr>') % (key, value)
            for key, value in rows if value)
        url = '%s/mail/view?model=crm.lead&res_id=%s' % (lead.get_base_url(), lead.id)
        body = Markup(
            '<div style="font-family:Arial,sans-serif;font-size:14px;">'
            '<p>%s</p><p>%s: %s &#160;&#8594;&#160; %s</p><table>%s</table>'
            '<p><a href="%s">%s</a></p></div>'
        ) % (intro, _("Status changed"),
             badge % (colors[old_status.title()], labels[old_status]),
             badge % (colors[new_status.title()], labels[new_status]),
             table, url, _("Open the RFQ"))
        company = lead.company_id or self.env.company
        self.env['mail.mail'].sudo().create({
            'subject': _("%(number)s: %(old)s → %(new)s", number=number,
                         old=labels[old_status], new=labels[new_status]),
            'body_html': body,
            'body': body,
            'email_from': company.sudo().email_formatted or self.env.user.email_formatted,
            'email_to': email_to,
            'email_cc': email_cc,
            'model': lead._name,
            'res_id': lead.id,
            'auto_delete': False,
        })
        cron = self.env.ref('mail.ir_cron_mail_scheduler_action', raise_if_not_found=False)
        if cron:
            cron.sudo()._trigger()     # send now instead of at the next scheduled run

    def _paseo_rfq_mail_approved(self):
        """Approved: tell the person who created the opportunity (approver in Cc)."""
        for lead in self:
            email_to = lead._paseo_rfq_creator_email()
            if not email_to:
                _logger.warning("RFQ %s approved: its creator has no e-mail address", lead.rfq_sequence)
                continue
            approver = lead._paseo_cc_partner()
            email_cc = approver.email_formatted if approver and approver.email_normalized \
                not in email_normalize_all(email_to) else False
            lead._paseo_rfq_status_mail(
                email_to, 'submitted', 'approved', _("Your RFQ has been approved."),
                details=[(_("Approved By"), lead.rfq_approved_by_id.name)], email_cc=email_cc)

    def _paseo_rfq_mail_approver(self, old_status, details=None):
        """Rejected / Lost -> Submitted: tell the RFQ approver."""
        intro = {
            'rejected': _("A rejected RFQ has been submitted again and is waiting for your approval."),
            'lost': _("A lost RFQ has been submitted again and is waiting for your approval."),
        }[old_status]
        for lead in self:
            approver = (lead.company_id or self.env.company).sudo().rfq_approver_id
            if not approver.email:
                _logger.warning("RFQ %s resubmitted: no RFQ approver with an e-mail address", lead.rfq_sequence)
                continue
            lead._paseo_rfq_status_mail(
                approver.email_formatted, old_status, 'submitted', intro, details=details)

    # ------------------------------------------------------------------
    # RFQ approval (mobile app: Submitted / Approved / Rejected)
    # ------------------------------------------------------------------
    def _paseo_rfq_notify(self, event, **values):
        """Hook called after an RFQ event, for every lead in ``self``.

        Events: rfq_approved, rfq_rejected, rfq_lost.
        Does nothing here; the mobile app module (jwt_provider2) overrides it to send the push
        notification to the employee who submitted the RFQ.
        """
        return True

    def _paseo_rfq_check_decider(self):
        """Only the company's RFQ approver or a Sales Administrator may decide."""
        if self.env.su:
            return
        for lead in self:
            if not lead.rfq_can_decide:
                raise UserError(_(
                    "Only the RFQ approver (%(approver)s) or a Sales Administrator can do this.",
                    approver=lead.rfq_approver_id.name or _("not configured")))

    def _paseo_rfq_close_approval_activities(self):
        """Remove the "Approve RFQ" to-do of the approver (if any)."""
        activity_type = self.env.ref('mail.mail_activity_data_todo', raise_if_not_found=False)
        if not activity_type:
            return
        self.sudo().activity_ids.filtered(
            lambda act: act.activity_type_id == activity_type
            and (act.summary or '').startswith(_("Approve RFQ"))).unlink()

    def _paseo_rfq_request_approval(self, note=None):
        """Mark as submitted and give the RFQ approver a to-do."""
        now = fields.Datetime.now()
        self.write({'rfq_approval_state': 'submitted', 'rfq_submitted_on': now})
        activity_type = self.env.ref('mail.mail_activity_data_todo', raise_if_not_found=False)
        for lead in self:
            approver = (lead.company_id or self.env.company).sudo().rfq_approver_id
            if not approver or not activity_type:
                continue
            lead._paseo_rfq_close_approval_activities()
            lead.sudo().activity_schedule(
                'mail.mail_activity_data_todo',
                user_id=approver.id,
                summary=_("Approve RFQ %s", lead.rfq_sequence or lead.name),
                note=note or False,
            )

    def action_rfq_approve(self):
        self._paseo_rfq_check_decider()
        leads = self.filtered(lambda lead: lead.rfq_approval_state != 'approved')
        if not leads:
            return True
        leads.write({
            'rfq_approval_state': 'approved',
            'rfq_approved_by_id': self.env.user.id,
            'rfq_approved_on': fields.Datetime.now(),
        })
        leads._paseo_rfq_close_approval_activities()
        for lead in leads:
            lead.message_post(body=Markup("<p><strong>%s</strong></p>") % _("RFQ approved"),
                              subtype_xmlid='mail.mt_note')
        leads._paseo_rfq_notify('rfq_approved', by_name=self.env.user.name)
        leads._paseo_rfq_mail_approved()
        return True

    def action_rfq_reject(self):
        """Open the wizard that asks for the rejection reason."""
        self._paseo_rfq_check_decider()
        return {
            'name': _("Reject RFQ"),
            'type': 'ir.actions.act_window',
            'res_model': 'paseo.rfq.decision.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_lead_ids': self.ids, 'default_mode': 'reject'},
        }

    def _paseo_rfq_team_of(self, user):
        """Department of the user's employee in this company, else the sales team: "(Sales)"."""
        self.ensure_one()
        employee = user.sudo().employee_ids.filtered(
            lambda emp: emp.company_id == self.company_id)[:1] or user.sudo().employee_ids[:1]
        return employee.department_id.name or self.team_id.name or False

    def _paseo_rfq_reject(self, reason):
        """Internal rejection: the employee fixes the RFQ in the app and resubmits it."""
        self._paseo_rfq_check_decider()
        reason = (reason or '').strip()
        if not reason:
            raise UserError(_("Please enter the rejection reason."))
        if self.filtered(lambda lead: not lead.active):
            raise UserError(_("A lost opportunity can't be rejected."))
        now = fields.Datetime.now()
        for lead in self:
            lead.write({
                'rfq_approval_state': 'rejected',
                'rfq_rejected_by_id': self.env.user.id,
                'rfq_rejected_by_team': lead._paseo_rfq_team_of(self.env.user),
                'rfq_rejected_on': now,
                'rfq_rejection_reason': reason,
                'rfq_approved_by_id': False,
                'rfq_approved_on': False,
            })
            lead.message_post(
                body=Markup("<p><strong>%s</strong></p><p>%s</p>") % (_("RFQ rejected"), reason),
                subtype_xmlid='mail.mt_note')
        self._paseo_rfq_close_approval_activities()
        self._paseo_rfq_notify('rfq_rejected', reason=reason, by_name=self.env.user.name)
        return True

    def _paseo_rfq_resubmit(self, by_name=None):
        """Rejected -> Submitted (called by the app's Edit & resubmit). The rejection is kept in
        the chatter; the fields are cleared. A deadline already passed is moved forward, else the
        daily job would mark the RFQ lost right away."""
        for lead in self:
            if lead.rfq_approval_state != 'rejected':
                raise UserError(_("Only a rejected RFQ can be resubmitted."))
            details = [(_("Rejection Reason"), lead.rfq_rejection_reason),
                       (_("Resubmitted By"), by_name or self.env.user.name)]
            vals = {
                'rfq_rejected_by_id': False,
                'rfq_rejected_by_team': False,
                'rfq_rejected_on': False,
                'rfq_rejection_reason': False,
                'rfq_resubmit_count': lead.rfq_resubmit_count + 1,
            }
            today = lead._paseo_today()
            new_deadline = False
            if lead.date_deadline and lead.date_deadline < today:
                days = (lead.company_id or self.env.company).sudo().rfq_deadline_days or DEFAULT_RFQ_DEADLINE_DAYS
                new_deadline = today + timedelta(days=days)
                vals['date_deadline'] = new_deadline
            lead.write(vals)
            body = Markup("<p><strong>%s</strong></p>") % _("RFQ resubmitted for approval")
            if by_name:
                body += Markup("<p>%s</p>") % _("Resubmitted from the mobile app by %s", by_name)
            if new_deadline:
                body += Markup("<p>%s</p>") % _("The RFQ deadline had passed and was moved to %s.",
                                                format_date(lead.env, new_deadline))
            lead.message_post(body=body, subtype_xmlid='mail.mt_note')
            # one e-mail only: not also the standard "activity assigned" one
            lead.with_context(mail_activity_quick_update=True)._paseo_rfq_request_approval()
            lead._paseo_rfq_mail_approver('rejected', details)
        return True

    def _paseo_rfq_back_to_submitted(self, by_name=None):
        """An approved RFQ edited from the app needs a new approval."""
        leads = self.filtered(lambda lead: lead.rfq_approval_state == 'approved')
        if not leads:
            return leads
        leads.write({'rfq_approved_by_id': False, 'rfq_approved_on': False})
        for lead in leads:
            lead.message_post(
                body=Markup("<p><strong>%s</strong></p><p>%s</p>") % (
                    _("RFQ changed after approval: sent for approval again"),
                    _("Changed from the mobile app by %s", by_name) if by_name else ''),
                subtype_xmlid='mail.mt_note')
        leads._paseo_rfq_request_approval()
        return leads

    # ------------------------------------------------------------------
    # automatic lost (cron) / renew
    # ------------------------------------------------------------------
    def _paseo_mark_lost(self, lost_reason, message):
        """Mark as lost with ``lost_reason`` and log ``message`` (plain text) in the chatter."""
        for lead in self:
            lead.message_post(
                body=Markup('<p><strong>%s</strong></p><p>%s</p>') % (_("Marked as lost automatically"), message),
                subtype_xmlid='mail.mt_note',
            )
        self.action_set_lost(lost_reason_id=lost_reason.id if lost_reason else False)
        self.get_lost_reason_banner(False if lost_reason else message)
        self._paseo_rfq_notify('rfq_lost')

    def write(self, vals):
        # a later RFQ deadline (today or after) on a lost opportunity renews it
        renew = self.browse()
        if vals.get('date_deadline') and not self.env.context.get('paseo_skip_renew'):
            deadline = fields.Date.to_date(vals['date_deadline'])
            renew = self.filtered(
                lambda lead: lead._paseo_is_lost() and deadline >= lead._paseo_today()
                and (not lead.date_deadline or deadline > lead.date_deadline))
        res = super().write(vals)
        renew._paseo_rfq_renew()
        # a deadline moved into the past is checked at once, not only by the daily job
        if 'date_deadline' in vals and not self.env.context.get('paseo_skip_auto_lost'):
            self._paseo_check_auto_lost()
        return res

    def action_unarchive(self):
        """Restoring a lost opportunity (Restore button) renews it too."""
        lost = self.browse()
        if not self.env.context.get('paseo_skip_renew'):
            lost = self.filtered(lambda lead: lead._paseo_is_lost())
        res = super().action_unarchive()
        lost._paseo_rfq_renew()
        return res

    def action_set_won(self):
        # winning a lost opportunity is not a renewal
        return super(CrmLead, self.with_context(paseo_skip_renew=True)).action_set_won()

    def _paseo_today(self):
        """Today in the salesperson's time zone (the cron user has none)."""
        self.ensure_one()
        tz = self.user_id.tz or self.env.user.tz or self.env.context.get('tz') or 'UTC'
        return fields.Date.context_today(self.with_context(tz=tz))

    def _paseo_check_auto_lost(self):
        """
        Open opportunities whose RFQ deadline is before today are marked as lost when:
          * they have no quotation (cancelled ones don't count), or
          * none is confirmed and every open quotation is past its expiration date
            (quotations cancelled by the "cancel expired quotations" job count as expired).
        Opportunities with a quotation still valid (or without expiration date) stay open.
        Returns the opportunities marked as lost.
        """
        # a rejected RFQ is being fixed by the employee: it is not lost while it waits
        leads = self.sudo().with_context(paseo_skip_auto_lost=True).filtered(
            lambda lead: lead.type == 'opportunity' and lead.active and lead.date_deadline
            and not lead.stage_id.is_won and not lead.is_sale_confirmed
            and lead.rfq_approval_state != 'rejected')
        if not leads:
            return self.browse()
        no_quote_reason = self.env.ref('paseo_ms_target.lost_reason_rfq_deadline_no_quotation',
                                       raise_if_not_found=False)
        expired_reason = self.env.ref('paseo_ms_target.lost_reason_quotation_expired',
                                      raise_if_not_found=False)
        lost = self.browse()
        for lead in leads:
            today = lead._paseo_today()
            if lead.date_deadline >= today:
                continue
            deadline = format_date(lead.env, lead.date_deadline)
            # no confirmed order here, so the orders left are open quotations (draft / sent)
            quotations = lead.order_ids.filtered(lambda order: order.state in ('draft', 'sent'))
            expired_cancelled = lead.order_ids.filtered(
                lambda order: order.state == 'cancel' and order.paseo_expired_cancel)
            if not quotations:
                message = _("The RFQ deadline (%(deadline)s) has passed without a quotation.",
                            deadline=deadline)
                reason = no_quote_reason
            elif all(q.validity_date and q.validity_date < today for q in quotations):
                expired = ', '.join('%s (%s)' % (q.name, format_date(lead.env, q.validity_date))
                                    for q in (quotations | expired_cancelled).sorted('id'))
                message = _("The RFQ deadline (%(deadline)s) has passed and every quotation has expired: "
                            "%(quotations)s.", deadline=deadline, quotations=expired)
                reason = expired_reason
            else:
                continue
            lead._paseo_mark_lost(reason, message)
            lost |= lead
        return lost

    @api.model
    def _cron_paseo_auto_lost(self):
        """Daily job: see _paseo_check_auto_lost()."""
        # +1 day: the per-lead check uses the salesperson's time zone, which can be ahead of UTC
        limit = fields.Date.today() + timedelta(days=1)
        leads = self.sudo().search([
            ('type', '=', 'opportunity'),
            ('active', '=', True),
            ('date_deadline', '!=', False),
            ('date_deadline', '<', limit),
            ('stage_id.is_won', '=', False),
            ('is_sale_confirmed', '=', False),
            ('rfq_approval_state', '!=', 'rejected'),
        ])
        lost_count = 0
        for lead in leads:
            try:
                with self.env.cr.savepoint():
                    lost_count += len(lead._paseo_check_auto_lost())
            except Exception:
                _logger.exception("RFQ deadline: could not mark opportunity %s (id %s) as lost",
                                  lead.rfq_sequence, lead.id)
        if lost_count:
            _logger.info("RFQ deadline: %d opportunity(ies) marked as lost", lost_count)

    def _paseo_is_lost(self):
        self.ensure_one()
        return self.type == 'opportunity' and not self.active and self.won_status == 'lost'

    def _paseo_new_stage(self):
        """The "New" stage, else the first open stage of the opportunity's team."""
        self.ensure_one()
        stage = self.env.ref('crm.stage_lead1', raise_if_not_found=False)
        if stage and not stage.is_won and (not stage.team_ids or self.team_id in stage.team_ids):
            return stage
        return self._stage_find(team_id=self.team_id.id, domain=[('fold', '=', False), ('is_won', '=', False)])

    def _paseo_rfq_renew(self):
        """Lost -> renewed: active again, CRM stage "New", RFQ approval "Submitted"."""
        if not self:
            return
        previous = {}
        for lead in self.with_context(paseo_skip_renew=True, paseo_skip_auto_lost=True):
            lost_reason = lead.lost_reason_id.name or lead.lost_reason_text
            previous[lead.id] = [(_("Previous Lost Reason"), lost_reason)]
            if not lead.active:
                lead.action_restore()       # reactivates, clears the lost reason, resets the probability
            vals = {
                'lost_reason_text': False,
                'lost_reason_banner': False,
                'rfq_renewed_on': fields.Datetime.now(),
                'rfq_approved_by_id': False,
                'rfq_approved_on': False,
                'rfq_rejected_by_id': False,
                'rfq_rejected_by_team': False,
                'rfq_rejected_on': False,
                'rfq_rejection_reason': False,
            }
            stage = lead._paseo_new_stage()
            if stage:
                vals['stage_id'] = stage.id
            # restored with a passed deadline: move it, else the daily job marks it lost again
            today = lead._paseo_today()
            if not lead.date_deadline or lead.date_deadline < today:
                days = (lead.company_id or lead.env.company).sudo().rfq_deadline_days or DEFAULT_RFQ_DEADLINE_DAYS
                vals['date_deadline'] = today + timedelta(days=days)
            lead.write(vals)
            lead.message_post(
                body=Markup('<p><strong>%s</strong></p><p>%s</p>') % (
                    _("RFQ renewed and sent for approval"),
                    _("New RFQ deadline: %s", format_date(lead.env, lead.date_deadline))),
                subtype_xmlid='mail.mt_note')
        self.with_context(paseo_skip_renew=True, mail_activity_quick_update=True)._paseo_rfq_request_approval()
        for lead in self:
            lead._paseo_rfq_mail_approver('lost', previous[lead.id])

    # ------------------------------------------------------------------
    # e-mails: the RFQ approver is in Cc of every e-mail sent from an opportunity
    # ------------------------------------------------------------------
    def _paseo_cc_partner(self):
        self.ensure_one()
        approver = (self.company_id or self.env.company).sudo().rfq_approver_id
        partner = approver.partner_id
        return partner if approver.active and partner.email_normalized else partner.browse()

    def _notify_get_recipients(self, message, **kwargs):
        recipients = super()._notify_get_recipients(message, **kwargs)
        if len(self) != 1:
            return recipients
        partner = self._paseo_cc_partner()
        # only when an e-mail goes to somebody else; alone, the approver stays in "To"
        if not partner or not any(r['notif'] == 'email' and r['id'] != partner.id for r in recipients):
            return recipients
        approver_data = next((r for r in recipients if r['id'] == partner.id), None)
        if not approver_data:
            approver_data = self.env['mail.followers']._get_recipient_data(
                self, 'user_notification', False, [partner.id])[self.id].get(partner.id)
            if not approver_data:
                return recipients
            recipients.append(approver_data)
        approver_data.update(notif='email', is_cc=True)
        return recipients

    def _notify_by_email_get_headers(self, headers=None):
        """Show the approver in the Cc header of the other recipients' copies."""
        headers = super()._notify_by_email_get_headers(headers=headers)
        if len(self) == 1:
            partner = self._paseo_cc_partner()
            current = headers.get('X-Msg-Cc-Add') or ''
            if partner and partner.email_normalized not in email_normalize_all(current):
                address = formataddr((partner.name or '', partner.email_normalized))
                headers['X-Msg-Cc-Add'] = ', '.join(filter(None, [current, address]))
        return headers


class CrmLeadLost(models.TransientModel):
    _inherit = 'crm.lead.lost'
    _description = 'Get Lost Reason'


    def action_lost_reason_apply(self):
        """Mark lead as lost and apply the loss reason"""
        self.ensure_one()
        if not is_html_empty(self.lost_feedback):
            self.lead_ids._track_set_log_message(
                Markup('<div style="margin-bottom: 4px;"><p>%s:</p>%s<br /></div>') % (
                    _('Lost Comment'),
                    self.lost_feedback
                )
            )
        res = self.lead_ids.action_set_lost(lost_reason_id=self.lost_reason_id.id)
        self.lead_ids.get_lost_reason_banner(self.lost_feedback)
        self.lead_ids._paseo_rfq_notify('rfq_lost')
        return res

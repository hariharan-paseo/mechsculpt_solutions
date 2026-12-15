from odoo import api, models


class MailMail(models.Model):
    _inherit = 'mail.mail'

    def _get_default_cc_company(self, vals):
        """Company whose default CC applies to this mail.

        Prefers the company written on the mail itself (multi-company setups
        where a document belongs to a company other than the sender's active
        one), and falls back to the active company.
        """
        company_id = vals.get('company_id')
        if company_id:
            company = self.env['res.company'].browse(company_id)
            if company.exists():
                return company
        return self.env.company

    def _is_default_cc_applicable(self, vals, company):
        """Whether the COMPANY default CC should be added to this mail.

        Does not affect the composer Cc, which the user typed deliberately
        for this one send.
        """
        if company.default_cc_notifications:
            return True
        message_id = vals.get('mail_message_id')
        if not message_id:
            return True
        message = self.env['mail.message'].browse(message_id)
        # 'notification' is the chatter follower broadcast; everything else
        # (email, comment, user_notification, auto_comment) is a real send.
        return message.message_type != 'notification'

    def _collect_cc_emails(self, vals):
        """Every address that should end up in Cc, in priority order."""
        emails = []

        # 1. Typed by the user in the Send dialog for this specific email.
        composer_cc = self.env.context.get('paseo_composer_cc')
        if composer_cc:
            emails += [e.strip() for e in composer_cc.split(',') if e.strip()]

        # 2. Standing company default.
        company = self._get_default_cc_company(vals)
        if self._is_default_cc_applicable(vals, company):
            emails += company.default_cc_partner_ids.filtered(
                'email').mapped('email')

        return emails

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            extra_cc = self._collect_cc_emails(vals)
            if not extra_cc:
                continue

            # Anything already on the mail (a template's Cc, for instance)
            # stays and wins position.
            merged = [
                email.strip()
                for email in (vals.get('email_cc') or '').split(',')
                if email.strip()
            ]
            seen = {email.lower() for email in merged}
            for email in extra_cc:
                if email.lower() not in seen:
                    merged.append(email)
                    seen.add(email.lower())
            vals['email_cc'] = ', '.join(merged)

        return super().create(vals_list)

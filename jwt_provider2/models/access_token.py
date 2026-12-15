from odoo import models, fields, api
from datetime import datetime, timedelta
from odoo.tools import DEFAULT_SERVER_DATETIME_FORMAT

class JwtAccessToken(models.Model):
    _name = 'jwt_provider.access_token'
    _description = 'Store user access token for one-time-login'

    token = fields.Char('Access Token', required=True, index=True)
    user_id = fields.Many2one('res.users', string='User', required=True, ondelete='cascade')
    expires = fields.Datetime('Expires', required=True)

    # Set only for tokens issued by the employee PIN login (/api/mech/employee/login).
    # user_id is then the shared Odoo API user, employee_id is the real person.
    employee_id = fields.Many2one('hr.employee', string='Employee', ondelete='cascade', index=True)
    company_id = fields.Many2one('res.company', string='Company', ondelete='cascade')

    is_expired = fields.Boolean(compute='_compute_is_expired')

    @api.depends('expires')
    def _compute_is_expired(self):
        # ======================= VALIDATION (DB expiry) ==========================
        # Odoo stores Datetime as naive UTC, so compare with fields.Datetime.now()
        # (naive UTC) instead of datetime.now() (server local time).
        now = fields.Datetime.now()
        for token in self:
            token.is_expired = not token.expires or now > token.expires
        # =========================================================================

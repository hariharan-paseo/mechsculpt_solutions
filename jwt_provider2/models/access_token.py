import hashlib
from datetime import timedelta

from odoo import models, fields, api

SESSION_PLATFORMS = [('ios', 'iOS'), ('android', 'Android'), ('web', 'Web')]


def token_hash(token):
    return hashlib.sha256((token or '').encode()).hexdigest()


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

    # ---- session details (My Profile > Signed-in devices) - new in 20.0.1.24.0 ----
    device_name = fields.Char('Device')
    platform = fields.Selection(SESSION_PLATFORMS)
    os_version = fields.Char('OS Version')
    app_version = fields.Char('App Version')
    ip_address = fields.Char('IP Address')
    city = fields.Char()
    last_active = fields.Datetime('Last Active')

    @api.depends('expires')
    def _compute_is_expired(self):
        # ======================= VALIDATION (DB expiry) ==========================
        # Odoo stores Datetime as naive UTC, so compare with fields.Datetime.now()
        # (naive UTC) instead of datetime.now() (server local time).
        now = fields.Datetime.now()
        for token in self:
            token.is_expired = not token.expires or now > token.expires
        # =========================================================================

    def unlink(self):
        '''
        Ending an employee session also removes its push token.

        A session that is ended by somebody else (another device, "sign out of all devices",
        PIN / password change, HR, archiving the employee) is remembered until it would have
        expired, so the phone is told "session_revoked" instead of "invalid token".
        Context mech_own_logout=True: the employee signed out on this device.
        '''
        sessions = self.sudo().filtered('employee_id')
        if sessions:
            self.env['mech.mobile.device'].sudo().with_context(active_test=False).search(
                [('session_id', 'in', sessions.ids)]).unlink()
            if not self.env.context.get('mech_own_logout'):
                now = fields.Datetime.now()
                self.env['mech.revoked.token'].sudo().create([{
                    'token_hash': token_hash(s.token),
                    'employee_id': s.employee_id.id,
                    'expires': s.expires,
                } for s in sessions if s.expires and s.expires > now])
        return super().unlink()

    @api.autovacuum
    def _gc_expired_sessions(self):
        '''Expired employee sessions are over: drop them and their push tokens.'''
        self.sudo().search([('employee_id', '!=', False),
                            ('expires', '<', fields.Datetime.now() - timedelta(hours=1))]).unlink()


class MechRevokedToken(models.Model):
    _name = 'mech.revoked.token'
    _description = 'Signed-out mobile session (hash only)'

    token_hash = fields.Char(required=True, index=True)
    employee_id = fields.Many2one('hr.employee', ondelete='cascade', index=True)
    expires = fields.Datetime(required=True)

    @api.autovacuum
    def _gc_revoked(self):
        self.sudo().search([('expires', '<', fields.Datetime.now())]).unlink()

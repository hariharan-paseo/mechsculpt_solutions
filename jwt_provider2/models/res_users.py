from urllib.parse import urljoin
from odoo.exceptions import AccessDenied
from odoo import api, models, fields
from ..JwtRequest import jwt_request

class Users(models.Model):
    _inherit = "res.users"

    access_token_ids = fields.One2many(
        string='Access Tokens',
        comodel_name='jwt_provider.access_token',
        inverse_name='user_id',
    )

    avatar = fields.Char(string='Avatar URL', compute='_compute_avatar')

    def _login(self, credential, user_agent_env):
        try:
            return super()._login(credential, user_agent_env)
        except AccessDenied:
            uid = jwt_request.verify(credential.get('password'))
            if not uid:
                raise
            return {
                'uid': uid.id,
                'auth_method': 'jwt',
                'mfa': 'skip',
            }

    def _check_credentials(self, credential, env):
        try:
            return super()._check_credentials(credential, env)
        except AccessDenied:
            if credential.get('type') != 'password':
                raise
            uid = jwt_request.verify(credential.get('password'))
            if not uid:
                raise
            return {
                'uid': uid.id,
                'auth_method': 'jwt',
                'mfa': 'skip',
            }

    @api.depends()
    def _compute_avatar(self):
        base = self.env['ir.config_parameter'].sudo().get_str('web.base.url')
        for u in self:
            u.avatar = urljoin(base, 'web/avatar/%d' % u.id)

    def to_dict(self, single=True):
        res = []
        for u in self:
            d = u.read(['email', 'name', 'avatar', 'company_id'])[0]
            res.append(d)

        return res[0] if single else res
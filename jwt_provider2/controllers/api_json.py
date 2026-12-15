# -*- coding: utf-8 -*-
from ..middlewares import require_groups
from odoo import http
from odoo.http import request
from odoo.addons.auth_signup.models.res_partner import SignupError
from ..JwtRequest import jwt_request
from ..util import is_valid_email


import logging
_logger = logging.getLogger(__name__)

SENSITIVE_FIELDS = ['password', 'password_crypt', 'new_password', 'create_uid', 'write_uid']


class JwtRPCController(http.Controller):

    @http.route('/api/rpc/hello', type='jsonrpc', auth='public', csrf=False, cors='*')
    @jwt_request.middlewares()
    def hello(self, **kw):
        '''
        example usage of middleware
        '''
        return jwt_request.response({ 'message': 'hello!', 'key_info': jwt_request.data.get('key_info') })

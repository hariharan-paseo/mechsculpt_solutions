from json import dumps
import datetime
import traceback
import functools
from odoo import http
from odoo.http import request, Response
from datetime import timedelta
from odoo import fields
from odoo.tools import DEFAULT_SERVER_DATETIME_FORMAT
from .middleware.MiddlewareData import MiddlewareData
from .middleware.MiddlewareException import MiddlewareException
from . import util
import jwt
import re
import logging
_logger = logging.getLogger(__name__)

SECRET_KEY = "EULOFuhetJ+CUdzE6PRBH6SEqn6RdvXVesGQw4wyImM="


class InvalidTokenException(Exception):
    pass


class JwtRequest:
    body = {}
    method = 'get'
    headers = {}
    token = ''
    data: MiddlewareData
    # list of main middlewares
    middleware_list = {}
    # list of innate middlewares
    innate = []

    def __init__(self):
        self.odoo_req = request
        self.data = MiddlewareData()


    def parse_request(self):
        '''
        This can only be called inside controller method.

        Parse and store request info { method, body, headers, token }
        '''

        method = str(request.httprequest.method).lower()
        try:
            body = http.request.params
        except Exception:
            body = {}
        headers = dict(list(request.httprequest.headers.items()))
        token = ''
        # checking headers
        if 'wsgi.input' in headers:
            del headers['wsgi.input']
        if 'wsgi.errors' in headers:
            del headers['wsgi.errors']
        if 'HTTP_AUTHORIZATION' in headers:
            headers['Authorization'] = headers['HTTP_AUTHORIZATION']
        if 'Authorization' in headers:
            try:
                # Bearer token_string
                token = headers['Authorization'].split(' ')[1]
            except Exception:
                pass
        self.method = method
        self.headers = headers
        self.body = body
        self.token = token


    def register_middleware(self, alias: str, handler):
        '''
        Register middleware handler.

        Parameters
        ----------
        `alias` : str
            alias of handler, e.g., `jwt`
        `handler` : callable(request Request)
            a handler to be execute. Must have **kw
        '''
        self.middleware_list[alias] = handler

    def middleware_always(self, handler):
        self.innate.append(handler)

    def _run_handler(self, handler, param=None, alias=''):
        try:
            if callable(handler):
                handler(req=self, data=self.data, param=param)
        except MiddlewareException as e:
            _logger.warning(f'Middleware [{str(alias or handler)}]: {str(e)}')
            message, code = e.build_response()
            return self.response(data=message, status=code)
        except Exception as e:
            _logger.warning(f'Middleware-generic [{str(alias or handler)}]: {str(e)}')
            # custom exception
            if getattr(e, 'response'):
                return e.response()
            # bad request
            return self.response({}, 400)


    def _parse_handler(self, handler):
        if callable(handler): return handler, None
        if type(handler) is tuple:
            h = self.middleware_list.get(handler[0])
            p = handler[1] if len(handler) > 1 else None
            return h, p
        if type(handler) is str:
            # look up middleware_list
            h = self.middleware_list.get(handler)
            if h and callable(h): return h, None
        return None, None


    def _requires_innate(self):
        for m in self.innate:
            handler, param = self._parse_handler(m)
            if handler:
                error = self._run_handler(handler, param)
                if error: return error


    def exec_middleware(self, alias):
        handler, param = self._parse_handler(alias)
        if handler:
            handler(req=self, data=self.data, param=param)


    def _requires_middlewares(self, *alias_list):
        '''
        Iterates each middleware to validate. Can only be called inside controller method.

        @return Response if any validation errors. Else none.
        '''
        for alias in alias_list:
            handler, param = self._parse_handler(alias)
            if handler:
                error = self._run_handler(handler, param, alias)
                if error: return error


    def _requires(self, *alias_list):
        '''
        Iterates each middleware to validate. Can only be called inside controller method.

        @return Response if any validation errors. Else none.
        '''
        error = self._requires_innate()
        if error: return error
        error = self._requires_middlewares(*alias_list)
        if error: return error


    def start(self):
        '''
        init events
        '''
        self.end_events = []
        self.parse_request()

    def end(self, response=None):
        '''
        trigger events
        '''
        for handler in self.end_events:
            if callable(handler):
                handler(req=self, res=response)

    def on_end(self, handler):
        self.end_events.append(handler)


    def middlewares(self, *alias_list):
        '''
        decorator for http controller
        '''
        def exec_http(handler):
            @functools.wraps(handler)
            def execute_all(*k, **kw):
                self.start()
                error = self._requires(*alias_list)
                # middleware error response
                if error:
                    self.end(error)
                    return error
                # controller response
                try:
                    response = handler(*k, **kw)
                    self.end(response)
                    return response
                except Exception as e:
                    self.end(e)
                    raise e
            return execute_all
        return exec_http


    def pure_middlewares(self, *alias_list):
        '''
        decorator for http controller, run middlewares without innate
        '''
        def exec_http(handler):
            @functools.wraps(handler)
            def execute_all(*k, **kw):
                self.start()
                error = self._requires_middlewares(*alias_list)
                # middleware error response
                if error:
                    self.end(error)
                    return error
                # controller response
                try:
                    response = handler(*k, **kw)
                    self.end(response)
                    return response
                except Exception as e:
                    self.end(e)
                    raise e
            return execute_all
        return exec_http


    def is_rpc(self):
        try:
            return request.endpoint.routing.get('type') in ('json', 'jsonrpc')
        except Exception:
            return request.httprequest.mimetype == 'application/json'


    def is_ok_response(self, status=200):
        return status >= 200 and status < 300


    def http_response(self, data={}, status=200):
        '''
        Response normal http request (with controller type='http')
        '''
        return Response(dumps(data), status=status, headers=[
            ('Content-Type', 'application/json'),
        ])


    def rpc_response(self, data={}, status=200):
        '''
        Response json rpc request (with controller type='jsonrpc')
        '''
        r = {
            'success': True if self.is_ok_response(status) else False,
            'code': status,
        }
        if not self.is_ok_response(status):
            return { **r, **data }
        return { **r, 'data': data }


    def response(self, data={}, status=200):
        '''
        Create a response to either http or rpc request
        '''
        if self.is_rpc():
            return self.rpc_response(data, status)
        return self.http_response(data, status)

    def response_500(self, data={}):
        return self.response(data, 500)

    def response_404(self, data={}):
        return self.response(data, 404)


    def create_token(self, user, type_users=None):
        try:
            # FIX: one expiry value (1 day, UTC) used for BOTH the JWT "exp"
            # claim and the DB "expires" field. Previously the JWT used
            # now + 60 minutes while the DB used now + 1 day, so the list view
            # showed "1 day" but jwt.decode() rejected the token much earlier.
            issued_at, exp = util.token_expiry_utc()
            partner = request.env['res.users'].browse(user["id"]).partner_id

            payload = {
                "user_id": user["id"],
                "partner_id": partner.id,
                "iat": int(issued_at.timestamp()),
                "exp": int(exp.timestamp()),
            }
            _logger.info("[jwt create] payload: %s", payload)

            token = jwt.encode(
                payload,
                util.key(),
                algorithm='HS256'
            )
            self.save_token(token, user['id'], exp)

            return token
        except Exception as ex:
            _logger.error(ex)
            raise

    def save_token(self, token, uid, exp):
        '''Save token to database

        `exp` is the same timezone-aware UTC datetime that went into the JWT
        "exp" claim. Odoo stores Datetime fields as naive UTC, so drop tzinfo.
        '''
        data = request.env['jwt_provider.access_token'].sudo().create({
            'user_id': uid,
            'expires': exp.replace(tzinfo=None),
            'token': token,
        })
        return data


    def get_state(self):
        '''
        get database state
        '''
        return {
            'd': request.session.db
        }


    def login(self, login, password, with_token=True):
        '''
        Try logging user in use their login & password.

        If `with_token` is `True`, will create a jwt token and return it on success or `false` on failure

        You can access the logged in user through `request.env.user`
        '''
        try:
            # Odoo 20: authenticate() is a module-level function in odoo.http.session.
            # Signature: authenticate(session, env, credential) -> auth_info dict
            from odoo.http.session import authenticate
            credential = {'login': login, 'password': password, 'type': 'password'}
            auth_info = authenticate(request.session, request.env, credential)
            uid = auth_info.get('uid') if auth_info else False
            if not uid:
                return False
            if with_token:
                return self.create_token(request.env.user)
            return uid  # with_token=False: just report the authenticated uid
        except Exception:
            _logger.exception('jwt_request.login failed')
            return False



    def logout(self, token=''):
        try:
            request.session.logout()
            if token:
                request.env['jwt_provider.access_token'].sudo().search([
                    ('token', '=', token)
                ]).unlink()
        except:
            pass


    def cleanup(self):
        # Clean up things after success request
        # use logout here to make request as stateless as possible

        request.session.logout()


    def verify(self, token):
        '''
        Check if jwt token existed in db and is not expired
        '''
        # ======================= VALIDATION (DB layer) ===========================
        # 1. The token must exist in jwt_provider.access_token (deleted on logout)
        # 2. Its DB "expires" must be in the future (see is_expired in the model)
        record = request.env['jwt_provider.access_token'].sudo().search([
            ('token', '=', token)
        ])

        if len(record) != 1 or record.is_expired:
            return False

        return record.user_id
        # =========================================================================


    def validate_token(self, token):
        '''
        Validate a given jwt token.

        Checks the token exists in the DB and the JWT signature/expiry are valid.
        Returns the decoded payload on success, raises InvalidTokenException on failure.
        '''
        # ======================= VALIDATION (entry point) ========================
        # Step 1 -> DB check   : self.verify()        (exists + DB expires)
        # Step 2 -> JWT check  : util.decode_token()  (signature + "exp" claim)
        # Both must pass. The "Token expired" error you saw came from step 2.
        # =========================================================================
        _logger.info(f'[jwt validate] token received: {token[:20]}...')
        db_user = self.verify(token)
        if not db_user:
            _logger.warning('[jwt validate] token not found in DB or is expired')
            raise InvalidTokenException()

        _logger.info(f'[jwt validate] DB check passed, user_id={db_user.id}')
        # decode token — raises jwt.ExpiredSignatureError / jwt.InvalidTokenError on failure
        payload = util.decode_token(token)
        _logger.info(f'[jwt validate] JWT decode passed: {payload}')
        return payload



jwt_request = JwtRequest()

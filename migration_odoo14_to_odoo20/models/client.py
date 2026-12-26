"""Small XML-RPC client for Odoo 14 (Odoo 14 has no JSON-2 API)."""
import http.client
import xmlrpc.client

from odoo import _
from odoo.exceptions import UserError


def rid(value):
    """Remote many2one value -> id."""
    if isinstance(value, (list, tuple)):
        return value[0] if value else False
    return value or False


def rids(value):
    return [rid(v) for v in (value or []) if rid(v)]


class _Transport(xmlrpc.client.Transport):
    def make_connection(self, host):
        conn = super().make_connection(host)
        conn.timeout = 180
        return conn


class _SafeTransport(xmlrpc.client.SafeTransport):
    def make_connection(self, host):
        conn = super().make_connection(host)
        conn.timeout = 180
        return conn


class RemoteClient:

    def __init__(self, url, database, login, secret, company_ids=None):
        url = (url or '').strip().rstrip('/')
        if '://' not in url:
            url = 'http://' + url
        self.url = url
        self.db = (database or '').strip()
        self.login = (login or '').strip()
        self.secret = (secret or '').strip()
        self.company_ids = list(company_ids or [])
        self.uid = None
        self._fields = {}
        self._models = None

    def _proxy(self, path):
        transport = _SafeTransport() if self.url.startswith('https') else _Transport()
        return xmlrpc.client.ServerProxy(self.url + path, transport=transport, allow_none=True)

    def _guard(self, fn, label):
        try:
            return fn()
        except xmlrpc.client.Fault as exc:
            lines = [l for l in str(exc.faultString).strip().splitlines() if l.strip()]
            raise UserError(_('Odoo 14 error on %(l)s: %(m)s', l=label, m=lines[-1] if lines else exc.faultCode))
        except (OSError, xmlrpc.client.ProtocolError, http.client.HTTPException) as exc:
            raise UserError(_('Cannot reach Odoo 14 at %(u)s: %(e)s', u=self.url, e=exc))

    def connect(self):
        self.uid = self._guard(
            lambda: self._proxy('/xmlrpc/2/common').authenticate(self.db, self.login, self.secret, {}), 'login')
        if not self.uid:
            raise UserError(_('Odoo 14 login failed: check database, user and password / API key.'))
        return self.uid

    def version(self):
        return self._guard(lambda: self._proxy('/xmlrpc/2/common').version(), 'version').get('server_version', '')

    def call(self, model, method, args=None, **kwargs):
        if not self.uid:
            self.connect()
        if self._models is None:
            self._models = self._proxy('/xmlrpc/2/object')
        context = dict(kwargs.pop('context', None) or {}, lang='en_US', active_test=False)
        if self.company_ids:
            context['allowed_company_ids'] = self.company_ids
        kwargs['context'] = context
        return self._guard(lambda: self._models.execute_kw(
            self.db, self.uid, self.secret, model, method, list(args or []), kwargs), '%s.%s' % (model, method))

    def fields(self, model):
        if model not in self._fields:
            self._fields[model] = self.call(model, 'fields_get', attributes=['type', 'relation']) or {}
        return self._fields[model]

    def search(self, model, domain, order='id'):
        return self.call(model, 'search', [domain], order=order) or []

    def read(self, model, ids, fields):
        ids = [i for i in ids if i]
        if not ids:
            return []
        known = self.fields(model)
        wanted = [f for f in fields if f in known]
        out = []
        for i in range(0, len(ids), 200):
            out += self.call(model, 'read', [ids[i:i + 200]], fields=wanted) or []
        return out

    def read_one(self, model, rec_id, fields):
        res = self.read(model, [rec_id], fields)
        if not res:
            raise UserError(_('%(m)s #%(i)s not found / not readable in Odoo 14.', m=model, i=rec_id))
        return res[0]

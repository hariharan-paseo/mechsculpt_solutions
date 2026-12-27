import logging

import requests

from odoo import _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


def rid(value):
    """Remote many2one value -> id (works for [id, name], id, {'id':..})."""
    if isinstance(value, (list, tuple)):
        return value[0] if value else False
    if isinstance(value, dict):
        return value.get('id') or False
    return value or False


def rids(value):
    """Remote x2many value -> list of ids."""
    return [rid(v) for v in (value or []) if rid(v)]


class RemoteClient:
    """Minimal Odoo 19 JSON-2 API client (Authorization: bearer <api key>)."""

    def __init__(self, url, database, api_key, company_id=None, timeout=180, all_company_ids=None):
        url = (url or '').strip().rstrip('/')
        if url and '://' not in url:
            url = 'http://' + url
        self.base = url
        self.database = (database or '').strip()
        self.api_key = (api_key or '').strip()
        self.company_id = company_id
        self.all_company_ids = list(all_company_ids or [])
        self._company_mode = None
        self.timeout = timeout
        self._fields = {}

    # ------------------------------------------------------------------
    def call(self, model, method, ids=None, active_test=False, **params):
        base_ctx = {'active_test': active_test, 'lang': 'en_US'}
        attempts = [None]
        if self.company_id:
            others = [c for c in self.all_company_ids if c != self.company_id]
            attempts = ([[self.company_id] + others] if others else []) + [[self.company_id]]
        if self._company_mode is not None and self._company_mode < len(attempts):
            attempts = attempts[self._company_mode:]
            offset = self._company_mode
        else:
            offset = 0
        headers = {
            'Authorization': 'bearer %s' % self.api_key,
            'Content-Type': 'application/json; charset=utf-8',
        }
        if self.database:
            headers['X-Odoo-Database'] = self.database
        url = '%s/json/2/%s/%s' % (self.base, model, method)
        for n, companies in enumerate(attempts):
            ctx = dict(base_ctx)
            if companies:
                ctx['allowed_company_ids'] = companies
            body = dict(params)
            body['context'] = ctx
            if ids is not None:
                body['ids'] = list(ids)
            try:
                resp = requests.post(url, json=body, headers=headers, timeout=self.timeout)
            except requests.RequestException as exc:
                raise UserError(_("Cannot reach Odoo 19 at %(url)s: %(err)s", url=self.base, err=exc))
            if resp.status_code == 200:
                self._company_mode = offset + n
                return resp.json()
            try:
                data = resp.json()
                msg = data.get('message') or data.get('name') or resp.text[:300]
            except ValueError:
                msg = resp.text[:300]
            if resp.status_code == 403 and 'invalid companies' in msg.lower() and n < len(attempts) - 1:
                continue  # the API user cannot switch to one of the companies: retry with the selected one only
            hint = ''
            if resp.status_code in (401, 403):
                hint = _(" (check the API key, database name and the user's access rights)")
            raise UserError(_("Odoo 19 error %(code)s on %(model)s.%(method)s: %(msg)s%(hint)s",
                              code=resp.status_code, model=model, method=method, msg=msg, hint=hint))

    def version(self):
        try:
            r = requests.post(self.base + '/web/webclient/version_info',
                              json={'jsonrpc': '2.0', 'method': 'call', 'params': {}}, timeout=30)
            return (r.json().get('result') or {}).get('server_version') or ''
        except Exception:  # noqa
            return ''

    # ------------------------------------------------------------------
    def fields(self, model):
        if model not in self._fields:
            self._fields[model] = self.call(model, 'fields_get', attributes=['type', 'relation']) or {}
        return self._fields[model]

    def search(self, model, domain, order='id', limit=None, active_test=False):
        params = {'domain': domain, 'order': order}
        if limit:
            params['limit'] = limit
        return self.call(model, 'search', active_test=active_test, **params) or []

    def read(self, model, ids, fields):
        ids = [i for i in ids if i]
        if not ids:
            return []
        known = self.fields(model)
        wanted = [f for f in fields if f in known]
        out = []
        for i in range(0, len(ids), 200):
            out += self.call(model, 'read', ids=ids[i:i + 200], fields=wanted) or []
        return out

    def read_one(self, model, rec_id, fields):
        res = self.read(model, [rec_id], fields)
        if not res:
            raise UserError(_("Record %(model)s #%(id)s not found / not readable in Odoo 19.",
                              model=model, id=rec_id))
        return res[0]

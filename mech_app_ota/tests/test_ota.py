# -*- coding: utf-8 -*-
# Run:  odoo-bin -c odoo.conf -d testdb -u mech_app_ota --test-enable --test-tags /mech_app_ota --stop-after-init
# (Odoo.sh runs these on development branches by itself.)
import hashlib
import io
import json
import zipfile
from datetime import datetime, timedelta

from odoo.exceptions import UserError, ValidationError
from odoo.tests import HttpCase, tagged
from odoo.tools.binary import BinaryBytes

BUILD = 987001     # a build number no real app uses


def make_zip(name='index.android.bundle', content=b'console.log(1)', extra=()):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr(name, content)
        for path in extra:
            archive.writestr(path, b'x')
    return buffer.getvalue()


@tagged('post_install', '-at_install')
class TestOta(HttpCase):

    def _bundle(self, publish=True, **values):
        data = make_zip(content=values.pop('content', b'console.log(1)'))
        bundle = self.env['mech.app.bundle'].create(dict({
            'name': 'test', 'platform': 'android', 'runtime_build': BUILD,
            'bundle_file': BinaryBytes(data)}, **values))
        if publish:
            bundle.action_publish()
        return bundle

    def _check(self, current=0, device='device-1', build=BUILD):
        response = self.url_open('/api/mech/app/ota/check?platform=android&build=%d&bundleVersion=%d&deviceId=%s'
                                 % (build, current, device))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['data']

    def _report(self, **body):
        return self.url_open('/api/mech/app/ota/report', data=json.dumps(body),
                             headers={'Content-Type': 'application/json'})

    def test_upload_rules(self):
        Bundle = self.env['mech.app.bundle']
        for data in (b'not a zip', make_zip('readme.txt'), make_zip('main.jsbundle'),
                     make_zip(extra=['../evil.js'])):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                Bundle.create({'name': 'bad', 'platform': 'android', 'runtime_build': BUILD,
                               'bundle_file': BinaryBytes(data)})
        first, second = self._bundle(publish=False), self._bundle(publish=False)
        self.assertEqual((first.bundle_version, second.bundle_version), (1, 2))
        self.assertEqual(first.sha256, hashlib.sha256(first.bundle_file.content).hexdigest())
        second.action_publish()
        with self.assertRaises(UserError):
            first.action_publish()                  # an older version would never be received
        with self.assertRaises(UserError):
            second.write({'bundle_file': BinaryBytes(make_zip(content=b'2'))})
        with self.assertRaises(UserError):
            second.unlink()
        second.action_rollback()
        with self.assertRaises(UserError):
            second.write({'state': 'published'})

    def test_update_download_and_rollback(self):
        self.assertEqual(self._check(), {'action': 'none', 'bundle': None})
        one = self._bundle()
        data = self._check()
        self.assertEqual((data['action'], data['bundle']['id']), ('update', one.id))
        download = self.url_open('/api/mech/app/ota/download/%d' % one.id)
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.headers['Content-Type'], 'application/zip')
        self.assertEqual(int(download.headers['Content-Length']), data['bundle']['sizeBytes'])
        self.assertEqual(hashlib.sha256(download.content).hexdigest(), data['bundle']['sha256'])
        self.assertEqual(self._check(current=1)['action'], 'none')
        self.assertEqual(self._check(build=BUILD + 1)['action'], 'none')   # never another native build

        two = self._bundle(content=b'console.log(2)')
        self.assertEqual(self._check(current=1)['bundle']['bundleVersion'], 2)
        two.action_rollback()
        self.assertEqual(self._check(current=2)['bundle']['bundleVersion'], 1)
        self.assertEqual(self.url_open('/api/mech/app/ota/download/%d' % two.id).status_code, 404)
        one.action_rollback()
        self.assertEqual(self._check(current=2), {'action': 'reset', 'bundle': None})

    def test_rollout_is_stable(self):
        bundle = self._bundle(rollout_percent=30)
        chosen = [d for d in range(300) if bundle._in_rollout('device-%d' % d)]
        self.assertTrue(50 < len(chosen) < 130, len(chosen))
        self.assertEqual(chosen, [d for d in range(300) if bundle._in_rollout('device-%d' % d)])
        bundle.rollout_percent = 0
        self.assertEqual(self._check()['action'], 'none')
        self.assertEqual(self._check(current=1)['action'], 'none')   # who has it keeps it

    def test_reports_and_broken_bundle(self):
        one = self._bundle()
        two = self._bundle(content=b'crash')
        for _i in range(2):
            self.assertEqual(self._report(bundleId=two.id, deviceId='device-1', status='rolled_back',
                                          error='crash on start').status_code, 200)
        self._report(bundleId=two.id, deviceId='device-1', status='rolled_back')
        event = two.event_ids
        self.assertEqual(event.error, 'crash on start')     # kept when a repeat has no message
        self.assertEqual((len(event), event.report_count, two.rolled_back_count), (1, 3, 1))
        self.assertEqual(self._check()['bundle']['id'], one.id)          # not offered again
        self.assertEqual(self._check(device='other')['bundle']['id'], two.id)
        for _i in range(3):
            self._report(bundleId=one.id, deviceId='device-2', status='failed')
        self.assertEqual(self._check(device='device-2')['bundle']['id'], two.id)
        self.assertEqual(self._report(bundleId=two.id, deviceId='d', status='nope').status_code, 400)
        self.assertEqual(self._report(deviceId='d', status='applied').status_code, 400)
        self.assertEqual(self._report(bundleId=999999999, deviceId='d', status='applied').status_code, 404)
        self.assertEqual(self.url_open('/api/mech/app/ota/check?platform=web&build=1').status_code, 400)
        self.assertEqual(self.url_open('/api/mech/app/ota/check?platform=ios').status_code, 400)

    def test_employee_from_earlier_report(self):
        bundle = self._bundle()
        employee = self.env['hr.employee'].create({'name': 'OTA tester'})
        Event = self.env['mech.app.bundle.event']
        Event._record(bundle, 'phone-1', 'downloaded', employee=employee)
        self.assertEqual(Event._record(bundle, 'phone-1', 'applied').employee_id, employee)
        self.assertFalse(Event._record(bundle, 'phone-2', 'applied').employee_id)

    def test_company_limit(self):
        company = self.env['res.company'].create({'name': 'OTA other company'})
        bundle = self._bundle(company_ids=[(4, company.id)])
        self.assertEqual(self._check()['action'], 'none')                # no token: global bundles only
        resolve = self.env['mech.app.bundle']._resolve
        self.assertEqual(resolve('android', BUILD, 0, 'd', company=company), ('update', bundle))
        self.assertEqual(resolve('android', BUILD, 0, 'd', company=self.env.company)[0], 'none')

    def _api_key(self, login, groups):
        user = self.env['res.users'].create({'name': login, 'login': login,
                                             'group_ids': [(6, 0, [self.env.ref(g).id for g in groups])]})
        return self.env['res.users.apikeys'].with_user(user).sudo()._generate(
            'rpc', 'test', datetime.now() + timedelta(days=1))

    def _upload(self, key, data, **fields):
        return self.url_open('/api/mech/app/ota/bundles', headers={'Authorization': 'Bearer %s' % key},
                             files={'file': ('b.zip', data, 'application/zip')},
                             data=dict({'platform': 'android', 'build': str(BUILD), 'name': 'api'}, **fields))

    def test_publish_api(self):
        key = self._api_key('ota_publisher', ['base.group_user', 'mech_app_ota.group_ota_manager'])
        plain = self._api_key('ota_plain', ['base.group_user'])
        self.assertEqual(self._upload(plain, make_zip()).status_code, 403)
        self.assertEqual(self._upload('wrong', make_zip()).status_code, 401)
        self.authenticate('admin', 'admin')     # a browser session alone is not accepted
        response = self.url_open('/api/mech/app/ota/bundles', headers={
            'Sec-Fetch-Dest': 'document', 'Sec-Fetch-Mode': 'navigate',
            'Sec-Fetch-Site': 'none', 'Sec-Fetch-User': '?1'})
        self.assertEqual(response.status_code, 401)
        self.authenticate(None, None)
        bad = self._upload(key, b'not a zip')
        self.assertEqual(bad.status_code, 400, bad.text)

        draft = self._upload(key, make_zip())
        self.assertEqual(draft.status_code, 201, draft.text)
        bundle = draft.json()['data']['bundle']
        self.assertEqual((bundle['state'], bundle['rolloutPercent'], bundle['bundleVersion']), ('draft', 10, 1))
        self.assertEqual(self._upload(key, make_zip()).status_code, 409)     # same zip again

        def post(action, **body):
            return self.url_open('/api/mech/app/ota/bundles/%d/%s' % (bundle['id'], action),
                                 data=json.dumps(body), headers={'Authorization': 'Bearer %s' % key,
                                                                 'Content-Type': 'application/json'})
        self.assertEqual(post('publish', rollout_percent=100).json()['data']['bundle']['state'], 'published')
        self.assertEqual(self._check()['bundle']['id'], bundle['id'])
        self.assertEqual(post('publish').status_code, 409)
        self.assertEqual(post('rollout', rollout_percent=500).status_code, 400)
        self.assertEqual(post('rollout', rollout_percent=50).json()['data']['bundle']['rolloutPercent'], 50)
        self.assertEqual(post('rollback').json()['data']['bundle']['state'], 'rolled_back')

        direct = self._upload(key, make_zip(content=b'2'), publish='true', rollout_percent='100')
        self.assertEqual(direct.json()['data']['bundle']['state'], 'published', direct.text)
        self.assertEqual(self.env['mech.app.bundle'].browse(direct.json()['data']['bundle']['id'])
                         .create_uid.login, 'ota_publisher')
        listed = self.url_open('/api/mech/app/ota/bundles?build=%d' % BUILD,
                               headers={'Authorization': 'Bearer %s' % key})
        self.assertEqual(len(listed.json()['data']['bundles']), 2)

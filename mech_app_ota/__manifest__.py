# -*- coding: utf-8 -*-
{
    'name': 'MechSculpt App OTA Updates',
    'summary': 'Over-the-air JavaScript bundles for the MechSculpt mobile app',
    'description': """
Upload OTA bundles, publish them to a share of devices, watch what the devices report
and roll back. Serves /api/mech/app/ota/check, /download/<id> and /report,
and /bundles for uploading and publishing from a build machine (tools/ota.js).
Native code changes still go through the stores (Mobile App Versions).
    """,
    'author': 'qnts',
    'license': 'LGPL-3',
    'category': 'Human Resources',
    'version': '20.0.1.1.0',
    'depends': ['jwt_provider2'],
    'data': [
        'security/ota_security.xml',
        'security/ir.access.csv',
        'views/mech_app_bundle_views.xml',
    ],
}

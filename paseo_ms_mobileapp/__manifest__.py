# -*- coding: utf-8 -*-
{
    'name': "Mobile App API",

    'summary': "REST CRUD API for res.company (Company Master), secured with paseo_ms_jwt_auth Bearer tokens",

    'description': """
Company Master API
===================

Provides a REST API to manage Company Master (res.company) records,
protected by the JWT Bearer authentication provided by the paseo_ms_jwt_auth module.

API Endpoints:
- GET    /api/companies           List companies (supports limit, offset, search)
- GET    /api/companies/<id>      Get a single company
- POST   /api/companies           Create a company
- PUT    /api/companies/<id>      Update a company
- DELETE /api/companies/<id>      Archive (deactivate) a company

All endpoints require: Authorization: Bearer <access_token>
(obtained from POST /api/auth/login in the paseo_ms_jwt_auth module)
""",

    'author': "PASEO",
    'website': "http://paseo.org.in/",

    'category': 'Technical',
    'version': '20.0.1.0.0',
    'license': 'LGPL-3',

    'depends': ['base', 'paseo_ms_jwt_auth'],
      
    'data': [],

    'installable': True,
    'application': False,
    'auto_install': False,
}

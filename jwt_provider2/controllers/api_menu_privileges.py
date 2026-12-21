# -*- coding: utf-8 -*-
"""
MechSculpt ESS - mobile app menu privileges (new in 20.0.1.22.0)

GET /api/mech/menu-privileges     Bearer <employee accessToken>

Returns which menus the app shows for the logged-in employee. The values are the
booleans on the employee's "Mobile App" tab (Menu Privileges):

    {"success": true, "statusCode": 200, "data": {
        "message": "Menu privileges fetched successfully",
        "crm": true, "leave": false, "expense": false, "overtime": false,
        "payslip": false, "my_attendances": true, "notices": true}}

My Attendances and Notices are on for everyone by default; CRM follows the employee's
"Is Salesperson" flag (HR can change any of them on the employee).
The employee always comes from the access token; nothing else is accepted.
"""
from odoo import http

from .api_mech import _response, _json_api
from .api_employee import _current_employee


class MechMenuPrivilegesController(http.Controller):

    @http.route('/api/mech/menu-privileges', type='http', auth='public', methods=['GET'],
                csrf=False, cors='*', save_session=False)
    @_json_api
    def menu_privileges(self, **kw):
        _record, employee, error = _current_employee(kw)
        if error:
            return error
        return _response(True, 200, {
            'message': "Menu privileges fetched successfully",
            **employee._mobile_menu_privileges(),
        })

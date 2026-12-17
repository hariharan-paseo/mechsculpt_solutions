# -*- coding: utf-8 -*-
import json
import re


def migrate(cr, version):
    """The stored employee tab still uses the removed field mobile_password_new. Take it out before
    the upgrade validates the employee form; the XML then writes the new tab. The view is edited,
    not deleted, because other views can inherit it."""
    cr.execute("""
        SELECT v.id, v.arch_db FROM ir_ui_view v
          JOIN ir_model_data d ON d.res_id = v.id AND d.model = 'ir.ui.view'
         WHERE d.module = 'jwt_provider2' AND d.name = 'view_employee_form_mobile_app'
    """)
    for view_id, arch in cr.fetchall():
        arch = {lang: re.sub(r'<field name="mobile_password_new"[^>]*/>', '', text)
                for lang, text in (arch or {}).items()}
        cr.execute("UPDATE ir_ui_view SET arch_db = %s WHERE id = %s", [json.dumps(arch), view_id])

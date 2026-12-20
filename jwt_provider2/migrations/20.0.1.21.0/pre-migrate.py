# -*- coding: utf-8 -*-
# The login e-mail template is noupdate; let this upgrade reload it once so the new store badges apply.
# The data file sets noupdate back to True after loading.


def migrate(cr, version):
    cr.execute("""
        UPDATE ir_model_data SET noupdate = FALSE
         WHERE module = 'jwt_provider2' AND name = 'mail_template_mobile_app_login'
    """)

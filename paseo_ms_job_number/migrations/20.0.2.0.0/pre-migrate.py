# -*- coding: utf-8 -*-
"""The dashboard used to be an OWL client action; it is now a server action
opening a form view, so the external id ``action_job_number_dashboard`` has to
change model. A record cannot change model in place, so the stale
``ir.actions.client`` and its ``ir.model.data`` row are dropped here, before
the data files are loaded.

Deleting from ``ir_actions`` cascades to ``ir_act_client``.
"""

XMLID = ('paseo_ms_job_number', 'action_job_number_dashboard')


def migrate(cr, version):
    cr.execute("""
        SELECT res_id FROM ir_model_data
         WHERE module = %s AND name = %s AND model = 'ir.actions.client'
    """, XMLID)
    row = cr.fetchone()
    if not row:
        return
    action_id = row[0]

    # Menus pointing at the old action: clear the reference so the menu is not
    # left dangling between the delete and the reload of the data files.
    cr.execute("""
        UPDATE ir_ui_menu SET action = NULL
         WHERE action = %s
    """, ('ir.actions.client,%s' % action_id,))

    cr.execute("""
        DELETE FROM ir_model_data
         WHERE module = %s AND name = %s AND model = 'ir.actions.client'
    """, XMLID)
    cr.execute("DELETE FROM ir_actions WHERE id = %s", (action_id,))

from odoo import SUPERUSER_ID, api

from odoo.addons.paseo_ms_target.hooks import _paseo_assign_target_groups


def migrate(cr, version):
    """New CRM Target security levels: keep existing sales users' access after the upgrade."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    _paseo_assign_target_groups(env)

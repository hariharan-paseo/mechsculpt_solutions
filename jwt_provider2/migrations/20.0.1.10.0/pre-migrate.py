from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """The old Push Notifications settings view uses a field that no longer exists.

    It has to go before the parent view is loaded, else the upgrade fails on view validation.
    The module's data files create it again with the new content.
    """
    env = api.Environment(cr, SUPERUSER_ID, {})
    view = env.ref('jwt_provider2.res_config_settings_view_form_mobile_push', raise_if_not_found=False)
    if view:
        view.unlink()

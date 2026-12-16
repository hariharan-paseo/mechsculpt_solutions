import logging

from odoo import SUPERUSER_ID, api
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)
OLD_PARAM = 'jwt_provider2.fcm_service_account'


def migrate(cr, version):
    """A key pasted in the old system parameter (readable by every admin) moves to mech.fcm.credential."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    param = env['ir.config_parameter'].search([('key', '=', OLD_PARAM)])
    if not param:
        return
    try:
        env['mech.fcm.credential']._mech_store((param.value or '').encode())
        _logger.info("Firebase key moved out of the system parameters")
    except UserError as exc:
        _logger.warning("The old Firebase key was not valid, upload the key file in Settings: %s", exc)
    param.unlink()

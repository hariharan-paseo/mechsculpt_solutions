# -*- coding: utf-8 -*-
from . import models


def uninstall_hook(env):
    # reminders and levels hold the module's levels and email templates, which are deleted first on uninstall
    env['nx.reminder'].sudo().search([]).unlink()
    env['nx.reminder.level'].sudo().with_context(active_test=False).search([]).unlink()

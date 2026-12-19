import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Pending permission / break requests that picked a job get the job's project (before this
    version they could end up on the company's default project). HR's own choice is kept: only
    requests still on the default project (or without one) are changed."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    Request = env['mech.mobile.request']
    requests = Request.search([
        ('state', '=', 'pending'), ('request_type', 'in', ('permission', 'break')), ('job_id', '!=', False)])
    fixed = 0
    for req in requests:
        project = Request._project_for_job(req.job_id, req.company_id)
        default = req.company_id.mobile_request_project_id
        if project and req.project_id != project and (not req.project_id or req.project_id == default):
            req.project_id = project
            fixed += 1
    _logger.info("jwt_provider2: %d pending permission / break request(s) linked to their job's project", fixed)

from odoo import fields, models


class MigrationMap(models.Model):
    _name = 'migration.map'
    _description = 'Odoo 19 -> Odoo 20 ID mapping'

    config_id = fields.Many2one('migration.config', required=True, ondelete='cascade', index=True)
    remote_model = fields.Char(required=True, index=True)
    remote_id = fields.Integer(required=True, index=True)
    local_model = fields.Char(required=True)
    local_id = fields.Integer(required=True)

    _remote_uniq = models.Constraint(
        'UNIQUE(config_id, remote_model, remote_id)',
        'This Odoo 19 record is already mapped.',
    )

from odoo import fields, models


class MigrationLog(models.Model):
    _name = 'migration.log'
    _description = 'Migration Log'
    _order = 'id desc'

    job_id = fields.Many2one('migration.job', ondelete='cascade', index=True)
    config_id = fields.Many2one(related='job_id.config_id', store=True)
    job_type = fields.Selection(related='job_id.job_type', store=True)
    remote_model = fields.Char('Odoo 19 Model')
    remote_id = fields.Integer('Odoo 19 ID')
    remote_name = fields.Char('Odoo 19 Record')
    status = fields.Selection([
        ('success', 'Migrated'),
        ('skipped', 'Skipped'),
        ('warning', 'Warning'),
        ('failed', 'Failed'),
    ], required=True, index=True)
    message = fields.Text('Message')
    res_model = fields.Char()
    res_id = fields.Integer()

    def action_open_record(self):
        self.ensure_one()
        if not (self.res_model and self.res_id):
            return False
        return {
            'type': 'ir.actions.act_window',
            'res_model': self.res_model,
            'res_id': self.res_id,
            'view_mode': 'form',
            'target': 'current',
        }

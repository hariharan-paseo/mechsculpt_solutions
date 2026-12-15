def _paseo_assign_target_groups(env):
    """Give existing sales users a CRM Target level so nobody loses the menus.

    Sales Administrators -> Target Administrator, other salespersons -> Own Target.
    Users who already have a CRM Target level are left untouched.
    """
    target_user = env.ref('paseo_ms_target.group_target_user', raise_if_not_found=False)
    target_admin = env.ref('paseo_ms_target.group_target_admin', raise_if_not_found=False)
    sale_user = env.ref('sales_team.group_sale_salesman', raise_if_not_found=False)
    sale_manager = env.ref('sales_team.group_sale_manager', raise_if_not_found=False)
    if not (target_user and target_admin and sale_user and sale_manager):
        return
    users = env['res.users'].with_context(active_test=False).search([
        ('share', '=', False),
        ('all_group_ids', 'in', sale_user.ids),
        ('all_group_ids', 'not in', target_user.ids),
    ])
    admins = users.filtered(lambda u: sale_manager in u.all_group_ids)
    if admins:
        target_admin.write({'user_ids': [(4, uid) for uid in admins.ids]})
    owners = users - admins
    if owners:
        target_user.write({'user_ids': [(4, uid) for uid in owners.ids]})


def post_init_hook(env):
    """Flag existing employees whose user is a CRM salesperson."""
    employees = env['hr.employee'].with_context(active_test=False).search([('user_id', '!=', False)])
    salespersons = employees.filtered(
        lambda emp: emp.user_id.has_group('sales_team.group_sale_salesman')
    )
    if salespersons:
        salespersons.write({'is_crm_salesperson': True})
    _paseo_assign_target_groups(env)

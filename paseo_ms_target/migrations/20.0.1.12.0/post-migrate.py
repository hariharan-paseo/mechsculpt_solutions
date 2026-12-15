import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Targets are now limited to companies using the target currency: list the existing
    targets that break the rule (they still work, but must be fixed before they can be edited)."""
    cr.execute("""
        SELECT t.id, t.name, string_agg(c.name || ' (' || cur.name || ')', ', ')
          FROM sale_employee_target t
          JOIN sale_employee_target_company_rel rel ON rel.target_id = t.id
          JOIN res_company c ON c.id = rel.company_id
          JOIN res_currency cur ON cur.id = c.currency_id
         WHERE c.currency_id != t.currency_id
         GROUP BY t.id, t.name
    """)
    for target_id, name, companies in cr.fetchall():
        _logger.warning(
            "Salesperson target %s (id %s) has companies in another currency than the target: %s. "
            "Remove them or change the target currency before editing it.", name, target_id, companies)

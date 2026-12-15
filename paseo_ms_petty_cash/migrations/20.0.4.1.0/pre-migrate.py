# -*- coding: utf-8 -*-
"""The dashboard no longer stores its company: it follows the active company."""


def migrate(cr, version):
    cr.execute("""
        ALTER TABLE paseo_petty_cash_dashboard
            DROP CONSTRAINT IF EXISTS paseo_petty_cash_dashboard_user_company_uniq
    """)
    cr.execute("""
        SELECT 1 FROM information_schema.columns
         WHERE table_name = 'paseo_petty_cash_dashboard' AND column_name = 'company_id'
    """)
    if cr.fetchone():
        cr.execute("ALTER TABLE paseo_petty_cash_dashboard ALTER COLUMN company_id DROP NOT NULL")

def migrate(cr, version):
    """CRM dashboard: "Only sales from leads" (checkbox) became "Count Sales"
    (From RFQs / All sales). Keep each user's previous choice."""
    cr.execute("""
        SELECT 1 FROM information_schema.columns
         WHERE table_name = 'paseo_crm_dashboard' AND column_name = 'sales_source'
    """)
    if not cr.fetchone():
        return
    cr.execute("""
        UPDATE paseo_crm_dashboard
           SET sales_source = CASE WHEN only_from_leads IS FALSE THEN 'all' ELSE 'rfq' END
    """)

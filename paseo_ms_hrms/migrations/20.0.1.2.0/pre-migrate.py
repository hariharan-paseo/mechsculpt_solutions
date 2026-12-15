# -*- coding: utf-8 -*-
"""Job Number changes from free text (20.0.1.1.0) to a link to the analytic account.
Keep any typed text aside so post-migrate can match it to an analytic account."""


def migrate(cr, version):
    cr.execute("""
        SELECT data_type FROM information_schema.columns
         WHERE table_name = 'hr_overtime_request' AND column_name = 'job_number'
    """)
    row = cr.fetchone()
    if row and row[0] in ('character varying', 'text'):
        cr.execute("ALTER TABLE hr_overtime_request RENAME COLUMN job_number TO hrms_job_number_text")

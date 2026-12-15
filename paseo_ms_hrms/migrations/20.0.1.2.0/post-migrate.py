# -*- coding: utf-8 -*-
"""Fill the new Job Number (analytic account) on existing overtime requests."""


def migrate(cr, version):
    # 1. Entries that already had a project: take the project's analytic account.
    cr.execute("""
        UPDATE hr_overtime_request r
           SET job_number = p.account_id
          FROM project_project p
         WHERE r.project_id = p.id AND r.job_number IS NULL AND p.account_id IS NOT NULL
    """)
    # 2. Free-text job numbers typed in 20.0.1.1.0: match on analytic account code, then name.
    cr.execute("""
        SELECT 1 FROM information_schema.columns
         WHERE table_name = 'hr_overtime_request' AND column_name = 'hrms_job_number_text'
    """)
    if not cr.fetchone():
        return
    cr.execute("""
        UPDATE hr_overtime_request r
           SET job_number = a.id
          FROM account_analytic_account a
         WHERE r.job_number IS NULL AND r.hrms_job_number_text IS NOT NULL
           AND (a.code = r.hrms_job_number_text OR a.name->>'en_US' = r.hrms_job_number_text)
    """)
    cr.execute("""
        UPDATE hr_overtime_request r
           SET project_id = p.id
          FROM project_project p
         WHERE r.project_id IS NULL AND r.job_number IS NOT NULL AND p.account_id = r.job_number
    """)
    cr.execute("ALTER TABLE hr_overtime_request DROP COLUMN hrms_job_number_text")

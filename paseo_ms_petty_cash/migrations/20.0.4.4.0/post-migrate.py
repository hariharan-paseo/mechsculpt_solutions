# -*- coding: utf-8 -*-
"""'Paid by Petty Cash' on vendor bills is now a many2many (several holders may pay one
bill), so the old single-holder column is copied into the new relation table."""

REL = 'account_move_petty_cash_journal_rel'


def migrate(cr, version):
    cr.execute("""
        SELECT 1 FROM information_schema.columns
         WHERE table_name = 'account_move' AND column_name = 'petty_cash_journal_id'
    """)
    if not cr.fetchone():
        return
    cr.execute("SELECT 1 FROM information_schema.tables WHERE table_name = %s", (REL,))
    if not cr.fetchone():
        return
    cr.execute("""
        INSERT INTO account_move_petty_cash_journal_rel (move_id, journal_id)
        SELECT m.id, m.petty_cash_journal_id
          FROM account_move m
         WHERE m.petty_cash_journal_id IS NOT NULL
           AND NOT EXISTS (
               SELECT 1 FROM account_move_petty_cash_journal_rel r
                WHERE r.move_id = m.id AND r.journal_id = m.petty_cash_journal_id)
    """)
    cr.execute("ALTER TABLE account_move DROP COLUMN IF EXISTS petty_cash_journal_id")

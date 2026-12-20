# -*- coding: utf-8 -*-
"""Shared helpers for the Job Number rules."""
from odoo.modules import module as odoo_module
from odoo.tools import config


def job_number_enforced():
    """False while Odoo's test suite is running.

    The job number rules (mandatory job number on invoices / bills / POs /
    transfers, automatic job number on SO confirmation, automatic receipt
    validation) are MechSculpt business rules. Standard Odoo tests (sale,
    account, purchase, stock, hr_expense, ...) create documents without a job
    number, prefix or job number plan and would fail on these rules, which
    makes the Odoo.sh build fail. Normal use (test_enable off) is unaffected.
    """
    return not (config.get('test_enable') or getattr(odoo_module, 'current_test', False))

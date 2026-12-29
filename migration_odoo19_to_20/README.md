# Odoo 19 -> Odoo 20 Migration

Install on the Odoo 20 server (`pip install requests` if missing), update apps list, install
"Odoo 19 to Odoo 20 Migration". Menu: **Odoo 19 Migration > Migration**.

## Odoo 19 side
Create an API key: My Profile > Account Security > New API Key. The key's user needs read access
to contacts, products, employees, expense categories, expenses, sales, stock and accounting (an admin / accountant / HR officer user is easiest).
The tool uses Odoo 19's JSON-2 API (`/json/2/...`) with `Authorization: bearer <key>`.

## Workflow (per company)
1. Fill URL / database / user / API key, click **Test Connection**.
2. Pick the Odoo 20 company and the matching Odoo 19 company.
3. **First** run **Migrate Chart of Accounts**, then **Migrate Journals**
   (required before invoices, bills or payments can be created).
4. Run **Migrate Contacts**, **Migrate Products**, then **Migrate Employees**.
5. Run **Migrate Expense Categories** before **Migrate Expenses**.
6. Set the date range (use the Previous/Next month buttons) and run **Migrate Expenses**, **Migrate Sales** or **Migrate Purchase**.
7. Watch progress on the job; read messages in the log; use **Retry Failed / Warnings**.

### Chart of Accounts & Journals
- Accounts are matched by **code** (then name + type). Missing accounts are created for the target company.
- Journals are matched by **code** then **name** on the same company. Missing journals are created with type, code, currency and default accounts mapped from Odoo 19.
- Re-running is safe (mapping table). Run CoA before Journals so default accounts exist.

## Expense migration notes
Expense categories are Odoo products marked `can_be_expensed` (or the legacy `hr_expense_ok` field). Employee records are mapped by source ID; existing employees are matched by work email first, then by a unique name. Departments and job positions are created/matched as employee prerequisites.

Expenses retain the employee, category/product, date, quantity, description, payment mode, vendor, currency, taxes, account where available, amount and approval outcome. The tool does **not** recreate posted journal entries, reimbursements/payments, or expense-sheet/report grouping. Paid/posted source expenses are imported as expense records with approval state retained where supported, and the log warns that accounting settlement was not recreated. Verify amounts, taxes, categories and approval states in Odoo 20 before posting or paying anything.

## Data Verification
Odoo 19 Migration > Data Verification: pick connection, date range (by order date) and scope, then Run Check.
It only reads both databases.

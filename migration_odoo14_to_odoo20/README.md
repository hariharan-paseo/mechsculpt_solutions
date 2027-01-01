# Odoo 14 -> Odoo 20 Migration

Install on the **Odoo 20** server (copy the folder into addons, update the apps list, install).
Nothing is installed on Odoo 14: it is read through XML-RPC. Menu: **Odoo 14 Migration**.
Take a database backup first and try on a copy.

## Before you start
* Create each company in Odoo 20 **with the same name** as in Odoo 14.
* For each company: install the chart of accounts, check taxes, journals, warehouse and lock dates.
* Turn on multi-currency rates if you invoice in foreign currencies.
* Use an Odoo 14 admin user (login + password or API key) with access to all companies.
* Give your Odoo 20 user access to all companies.

## Steps
1. Create a setup: URL, database, login, key. **Test Connection**.
2. **Create setup for every company** (one setup per company).
3. Leave the dates empty for everything, or set a range.
4. **Migrate Everything** (runs Contacts, Products, Sales, Deliveries, Invoices, Payments in order),
   one company after the other or together. Or use the separate buttons.
5. Check the job logs; **Retry Failed / Warnings**.
6. **Update number sequences** in each setup before creating new documents.

## No duplicates
A record already migrated (mapping table), or with the same name / number in Odoo 20, is linked and not
created. Existing Odoo 20 records are not changed, except that missing files and empty images, codes or
costs are added. If an order, delivery, invoice or payment number exists for a **different partner**, it
is not migrated and a warning is logged. An order that already had its own deliveries or invoices in
Odoo 20 gets no extra ones. Matching is by name: two different people or products with the same name
become one record.

## Limits
* Deliveries are history only: **no stock quantities** are moved. Load opening stock separately.
* Opening balances / manual journal entries, purchase orders and receipts are not migrated.
  Do not also import these invoices and payments as opening balances (they would be counted twice).
* Vendor bills and vendor payments only when "Also vendor bills" is ticked.
* Not copied: chatter messages, pricelist rules, lots / serial numbers, link-type attachments.
* Exchange rates come from Odoo 20, so check foreign-currency totals.
* `job_code` (Odoo 14) becomes `job_number_id` (matched by analytic account name or code, else created).
  The first line's product is put in the header product field.
* Custom fields: list them in "Extra ... fields", e.g. `x_studio_job_number:job_number_id`.

## Updating from an earlier copy
Replace the folder, restart Odoo and **Upgrade** the module (do not uninstall). Then run **Invoices**:
drafts that were posted in Odoo 14 get their job number, are posted, and payments are reconciled.

## Data Verification (1.4)
Odoo 14 Migration > Data Verification: pick a setup, date range, Run Check. Read-only.

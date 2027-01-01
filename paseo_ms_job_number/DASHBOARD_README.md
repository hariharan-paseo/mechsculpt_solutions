# Job Number Dashboard

Added to `paseo_ms_job_number` in `20.0.2.0.0`, current version `20.0.2.8.0`.
Built for **Odoo 20**.

## 2.7.1

* The current company name is back under the title.
* *All selected companies* is shown above *Income and cost per month*.

## 2.6.0

* Filter dropdowns of equal width, shorter Job number field, labels aligned with their values.
* *Job-wise summary*: 40 job numbers per page (previous / next), loss-making
  ones first; the table scrolls inside its card with a fixed header. Changing
  a filter goes back to page 1.

## 2.4.0

* Company / period line, company chip, tile group titles and the commitments
  note removed; the company is the one shown in the switcher (top right).
* Every filter has a label: Year, Quarter, Month, State, Job number.
* *All allowed companies* renamed *All selected companies*, shown below
  *Income and cost per month*, both full width.

## 2.3.0

* **Status filter:** *Cancel* added; cancelled job numbers are labelled
  *Cancel* in the job-wise summary (they were labelled *Done*).
* **Layout:** *Income and cost per month* is below the *Job-wise summary*, in one row with *All allowed companies*;
  the *Income and cost* section is removed.
* **Job Numbers list:** rows with a negative balance are red.
* **Company:** the Job Number Prefix accepts hyphens (`JB-HYM`).

## 2.2.0

* **Document tiles:** label and icon on one row (they overlapped on long
  labels); grouped into *Booked - in gross margin* and *Commitments - not
  booked yet*; coloured left edge and icon (income green, cost orange,
  commitments blue); tooltip on every tile; tiles with nothing behind them
  are muted and say "No ... yet".
* **Whole amounts** on KPI cards, tiles, bars and the trend chart
  (`hide_trailing_zeros`); the tables and the lists they open keep paise.
* **Cost card** shows *Bills / Expenses / Employee* and is not clickable any
  more (it opened vendor bills only). **Margin %** shows "-" without income.
* **Fix - expense bills counted twice:** `('line_ids.expense_id', '=', False)`
  matched every bill (each has tax / payable lines without an expense). Now
  `('line_ids', 'not any', [('expense_id', '!=', False)])`.
* **All allowed companies:** same formula as the dashboard (invoices - bills,
  expenses and employee cost) and honours the Status filter.
* **Period:** Quarter / Month hidden when Year is *All*; the trend card says
  "Last 12 months" in that case. Empty months have no "0" label; loss months
  are marked red.
* **Job-wise table:** job number links to the record
  (`/odoo/account.analytic.account/<id>`); loss-making jobs first and
  highlighted, then by income; *Documents* no longer counts timesheet lines.

## 2.1.0

* **User form:** Settings > Users > Access Rights now shows
  **Job Number: No / Own Documents / Administrator**. Same xml ids as 2.0.0,
  so users keep their level on upgrade.
* **Own Documents is enforced in the app:** the dashboard and the
  Job Number > Job Numbers list only show the user's own job numbers
  (Responsible, or created by them). Administrators see all.
* **Dashboard follows the company switcher:** selecting a company at the top
  right reloads the page (standard Odoo) and the dashboard opens on that
  company's job numbers. The company chip in the filter bar shows it and is
  not editable any more. The job-number filter is remembered per company.
* **Fix:** users without accounting rights got an AccessError on the
  dashboard (domains went through `plan_id.is_job_number_plan`, and only
  accounting users may read analytic plans). The plan is now looked up as
  superuser and filtered by id.

### Tested on a real Odoo 20 server (community 20.0 + a stub for Enterprise `accountant`)

* Installed 2.0.0, created two companies, job numbers and an Own / an
  Administrator / a No-access user with remembered dashboard filters, then
  upgraded to 2.1.0: upgrade clean, users kept their levels, remembered
  filters kept.
* 40 scripted checks pass with the Analytic Accounting setting off and 39/39
  with it on (one check does not apply there, see below): user-form options,
  company switch A to B and back (dashboard reads run on a read-only
  PostgreSQL cursor, as Odoo 20's `web_read` route does), Own vs
  Administrator scope on the dashboard, list and drill-downs, No-access users
  blocked from menus and both actions, filter memory per company through
  `web_save`, onchange, view loading, new users.
* Same flow over HTTP (`/web/action/run`, `web_read` with
  `allowed_company_ids` reordered as after a switch): reads served read-only,
  no write fallback.
* Backend asset bundle compiles with the new SCSS; fresh install clean.

## What was verified before shipping 2.0.0

Static checks run over the finished module: all Python and XML parse; every
file in the manifest exists and every file on disk is in the manifest; every
model file is imported; every XML id referenced resolves; every `<field>` and
`<button>` in the dashboard view exists on the model; all 25 computed fields
are assigned by `_dashboard_values` (an unassigned one raises at render); every
`Markup` template's placeholder count matches its argument count; every
`_read_group` unpacking matches its groupby + aggregate arity; and no Odoo
19/20-removed API (`ir.rule`, `ir.model.access`, `res.groups.category_id`,
`groups_id`, `<tree>`, `attrs=`, `states=`, `t-esc`, `useState`,
`_sql_constraints`) appears anywhere.

Only `//sheet` and `//search` are used as xpath targets on core views, because
those are the two the original module already proved exist on this build.

## Installing

Stop the server, then:

```bash
./odoo-bin -c <your.conf> -d test_db -u paseo_ms_job_number --stop-after-init
```

This upgrade also creates the missing `purchase_order.job_number_id` column that
caused the original RPC error.

Two copies of this module exist on disk (`custom_addons/mechsculpt20/` and
`custom_addons/mechsculpt_enterprise/`). Deploy into whichever comes **first**
in `addons_path`, or the upgrade picks up the other copy.

## Built the same way as `paseo_ms_petty_cash`

**No custom JavaScript.** The dashboard is a normal model whose figures are
computed in one pass and rendered as `fields.Html` built with `Markup`, shown in
an ordinary form view with SCSS. This is the same approach as the petty cash
dashboard, and it avoids the Owl 3 API entirely.

Odoo 20 APIs used throughout: `ir.access` (not `ir.model.access` / `ir.rule`),
`res.groups.privilege` (not `res.groups.category_id`), `self.env._()`,
`_read_group`, `<list>` and `ir.actions.server` with a `path`.

## Menu

```
Job Number (app)
├── Dashboard     <- new
└── Job Numbers   <- the existing list, now a child
```

## Access levels (user form)

| Choice | Effect |
|---|---|
| **No** | No Job Number app, no dashboard (menus hidden, both actions refused). |
| **Own Documents** | Dashboard and Job Numbers list: only job numbers where they are Responsible, or which they created. Can create / edit those. |
| **Administrator** | Every job number of the companies they may access, plus the all-companies block on the dashboard. |

A **Responsible** (`user_id`) field is on the job number. It defaults to the
current user and is set from the sales order's salesperson when the job number
is generated. Job numbers with no Responsible fall back to matching on the
creator.

Why the app filters explicitly: Accounting gives every internal user read
access to every analytic account (and with the Analytic Accounting setting on,
full access). `ir.access` permissions are OR-ed, so the "Own Documents" row
alone cannot hide other users' job numbers. The dashboard (`_job_domain`) and
the Job Numbers menu (a server action, `action_open_job_numbers`) therefore add
`user_id = me OR create_uid = me` for non-administrators. Job numbers still
appear in sales / purchase / invoice dropdowns as before. Editing another
user's job number is blocked by the "Own Documents" row only while Analytic
Accounting is off; with it on, Odoo itself grants every internal user full
access to analytic accounts.

## Company and multi-company

The dashboard's company is always the company selected in the switcher
(`env.company`), computed on every read; nothing is written while reading. When
the switcher changes, Odoo reloads the page and the dashboard opens on the new
company. Figures of two companies are never summed, because they can be in
different currencies.

The job-number filter is stored for all companies (`job_selection_ids`, same
table as 2.0.0's `job_filter_ids`); the filter bar shows and edits only the
current company's part (`job_filter_ids`, computed with an inverse). Switching
away and back brings the selection back.

Administrators with several companies ticked in the switcher get an extra
"All selected companies" block at the bottom: one line per company, **each in
its own currency**, never added together.

## Filters (requirement 3)

Year, **Quarter**, Month, Status (In use / Done / Cancel) and a Job Numbers multi-select.
Month wins over quarter when both are set. Everything is remembered per user.

## How the figures are built (requirements 4 and 5)

**Gross Margin = Customer Invoices − (Vendor Bills + Expenses + Employee Cost)**

| Bucket | Model | Filter | Amount |
|---|---|---|---|
| Customer Invoices | `account.move` | `out_invoice`/`out_refund`, posted | `amount_untaxed_signed` |
| Vendor Bills | `account.move` | `in_invoice`/`in_refund`, posted | `−amount_untaxed_signed` |
| Expenses | `hr.expense` | approved / posted / in_payment / paid | `total_amount` |
| Employee Cost | `account.analytic.line` | has project **and** employee | `−amount` |
| Sales Orders | `sale.order` | `sale` | `amount_untaxed` |
| Purchase Orders | `purchase.order` | `purchase`/`done` | `amount_untaxed` |
| Receipts | `stock.picking` | incoming, done | count |

Untaxed amounts throughout: tax is neither income nor cost. Only posted
documents and real timesheets enter the margin, so it reconciles with the
ledger. Sales orders, purchase orders and receipts are shown separately and
marked "not booked" — counting a purchase order *and* its bill would double the
cost.

Everything joins on the `job_number_id` this module already sets, except
timesheets, which reach the job through `project.account_id` (the module points
the sales order's project at the job number). That avoids depending on the
per-plan analytic column name, which varies by version.

Bills generated by expense sheets are excluded from Vendor Bills
(`line_ids.expense_id = False`) so they are not counted twice.

Every KPI card and document tile opens the real records in a standard Odoo list,
carrying the current filters.

## Theming (requirements 10 and 11)

Same logo palette as the petty cash dashboard, so the two read as one suite:
brand orange `#f18a45`, brand blue `#476d9e`, brand grey `#7d7874`. Income is
always green, cost always orange, a negative margin red. Every surface colour
resolves to a Bootstrap/Odoo variable (`--bs-body-bg`, `--bs-border-color`,
`--bs-secondary-color`, `--bs-tertiary-bg`), so light and dark mode both follow
the user's setting. One radius, one border and one card shell throughout.

## Worth checking once it loads

1. **Income** against the posted customer invoice list for one month.
2. **Cost non-zero** — a zero would point at the `hr.expense` state values.
   I took `('approved', 'posted', 'in_payment', 'paid')` from the petty cash
   module's own `SPENT_STATES`, so they should be right for this build.
3. **A non-admin user** with "Own Documents": the dashboard and Job Numbers
   list only show their job numbers (see Access levels for why this is done
   in the app and not only with `ir.access`).
4. `purchase.order.amount_untaxed` and `sale.order.amount_untaxed` are in
   **order** currency, not company currency. If you trade in several currencies
   those two commitment figures drift; they are not part of the margin.

# Petty Cash Management — `paseo_ms_petty_cash` 20.0.4.2.0 (Odoo 20 Enterprise / Community)

Petty cash on **Odoo standard objects**, multi-company, every operation under the single
**Petty Cash** main menu, with a live dashboard (XML + SCSS only, no custom JavaScript).

## Standard objects
| Petty cash concept | Odoo object |
|---|---|
| Cash holder | `account.journal` type *Cash* per employee (own cash account, code PC01…) |
| Approver | `hr.employee.expense_manager_id` |
| Send funds / Return cash | `account.move` entries (holder cash ↔ bank / cash journal) |
| Holder → holder transfer | two `account.move` (one per holder) through the reconciled transfer account |
| Expense | `hr.expense` paid by company from the holder journal (standard approval) |
| Purchase bill | vendor bill of a purchase order (`purchase.order` → `account.move` *in_invoice*), paid from an employee's petty cash journal |
| Ledger / statement | `account.move.line` on holder cash accounts |
| Categories | expense products (`product.product`, *Can be Expensed*) |

## Multi-company / currency rule
Each company keeps its own currency. Petty cash moves **only inside one company and only in that
company's currency** – enforced on holders, expenses, vendor bills, funding and return journals,
and holder transfers (same company only). The dashboard shows the active company in its currency;
managers with several companies selected also get an overview line per company, each in its own
currency (amounts in different currencies are never added together).

## Menu
* **Dashboard**
* **Operations** (actions only): Record Expense · Pay Purchase Bills · Record Purchase Bill · Send Funds · Holder Transfer ·
  Return Cash · Approve Expenses · New Cash Holder
* **Cash Holders**: My Petty Cash · All Cash Holders
* **Reporting**
  * *Reports*: **Petty Cash Statement** (from / to date, by employee, PDF or on screen) · Cash Ledger ·
    Holder Balances · Spending Analysis
  * *Registers* (list views): Expenses · Purchase Bills · Fund Transfers · Holder Transfers · Cash Returns ·
    All Journal Entries
* **Configuration**: Settings · Expense Categories · Employees

## Purchase bills paid by petty cash
**Purchase Bills** (dashboard button, *Operations › Pay Purchase Bills*, KPI card) lists every vendor bill
of a purchase order that is not paid yet (draft or confirmed, partially paid included), with PO
reference, vendor, due date and amount due. Select one or more bills → **Pay from Petty Cash** →
choose the employee (cash holder) and date: the wizard lists each selected bill with an editable
**Amount to Pay** (defaults to the full amount due). Reduce it on any bill for a **partial payment** —
the rest stays due on the bill (payment status *Partially Paid*) and can be paid off later the same
way. The wizard shows the holder's cash in hand and the balance after payment, confirms draft bills,
pays each bill with a standard payment from the holder's petty cash journal and tags it *Paid by Petty
Cash*. The same button is on the bill form. Bills paid this way are listed in *Reporting › Registers ›
Purchase Bills*. Only company-currency bills of the holder's company can be paid; the holder balance is
checked (unless negative is allowed).

## Purpose and Reason
*Purpose* is required wherever it appears: the overall purpose on **Send Funds** and the per-holder
purpose line (it defaults from the overall purpose but can be edited per holder). *Reason* is required
on **Holder Transfer** (cash handed from one holder to another) since it is the only description kept
for that movement.

## Funds received from the bank
Every **Send Funds** entry records which bank or cash journal the money came from. The holder's
notification, the Dashboard's *Recent transactions*, and *Reporting › Registers › Fund Transfers* all
show **"Received from Bank: ⟨journal⟩"** (or *Cash*) together with who sent it and the purpose, so it is
clear when a manager has transferred money in from the company bank account.

## Petty Cash Statement
Reporting › Petty Cash Statement (also on the holder form and the dashboard): period, employees
(empty = all holders of the company; holders can only print their own), include closed holders.
Per holder: opening balance, funds received, holder transfers, spent, returned, closing balance and
every movement with a running balance, in the company currency.

## Dashboard
Quick actions · period / department / holder filters · clickable KPI cards (cash in hand, funds sent,
spent = expenses + purchase bills, waiting approval, holders needing attention, purchase bills to pay) –
each KPI card has its own colour per operation, the cash-flow steps and recent transactions are tinted the same way · cash-flow
strip · approval queue with one-click approve · balance by holder vs limit · spending by category
(expense categories + bill products) · top vendors · 6-month trend · recent transactions · company
overview · holder cards. Computed in one pass with grouped queries (~15 SQL queries whatever the volume).
Holders see only their own petty cash.

## Security
* **User: Own Petty Cash** – own holder, ledger, expenses, statement; transfers from own cash if allowed.
* **Manager: All Petty Cash** – implies *Expenses: All Approver* and *Accounting: Billing*.

## Settings
Auto-approve limit · receipt mandatory · low-balance % · post expenses on approval · pay vendor bills
on confirmation · default "Paid From" journal · holders can transfer between themselves · transfer account.

Tested on Odoo 20.0: fresh install, upgrade from 2.x, two companies with different currencies
(INR / USD), full flow and every menu for user and manager.

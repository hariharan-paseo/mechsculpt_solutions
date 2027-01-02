# MechSculpt ESS – Mobile API (new in 20.0.1.2.0 – 20.0.1.7.0)

Every response has the same shape, and the HTTP status equals `statusCode`:

```json
{ "success": true, "statusCode": 200, "data": { ... } }
```

Errors put a readable text in `data.message` that you can show to the user.

**Auth:** Send the `accessToken` from a login response as `Authorization: Bearer <accessToken>`.
**Body:** POST bodies are JSON (`Content-Type: application/json`).

## Pagination (every list API)

All list APIs are GET. Send `page` (from 1, default 1), `limit` (1–100, default 20) and `q` (search) in the URL, e.g. `GET /api/mech/companies?page=1&limit=10`.

```json
"pagination": { "page": 1, "limit": 20, "total": 57, "totalPages": 3, "hasNext": true, "hasPrevious": false }
```

For infinite scroll, keep asking for `page + 1` while `hasNext` is true.
An invalid `page` or `limit` returns 400.

---

## 1. Company list (public)
`GET /api/mech/companies?page=1&limit=20`

```json
{ "companies": [ { "id": 1, "name": "MechSculpt", "logoUrl": "https://…", "email": null, "phone": null } ],
  "count": 1, "pagination": { … } }
```

## 2. Company search (public)
`GET /api/mech/companies/search?q=mech&page=1&limit=20`

This matches company names, ignoring case. An empty `q` returns the full list. The response matches the company list and adds `"search": "mech"`.

## 3. Employee email login (public)
`POST /api/mech/employee/login/email`

```json
{ "email": "ravi@mechsculpt.com", "password": "Secret123", "company_id": 1, "remember_me": true }
```

`company_id` is optional. It is needed only when the same email is used in more than one company (you get a 409 asking for it).
The success response is the same as PIN login: `accessToken`, `tokenType`, `expiresAt`, `employee_id`, `employee_name`, `company_id` and `company_name`.

| Status | When |
|---|---|
| 400 | Email or password missing, or the email is invalid |
| 401 | Wrong email or password |
| 403 | HR has not set an app password for this employee |
| 409 | The email is used in several companies (send `company_id`) |
| 429 | 10 wrong attempts in 15 minutes |

HR sets the password on the employee's **Mobile App** tab. The login email is the employee's **Work Email**.

## 4. Forgot PIN (public)
`POST /api/mech/employee/pin/forgot`

```json
{ "company_id": 1, "contact": "ravi@mechsculpt.com", "reason": "optional note" }
```

`contact` can be the employee's work or private email, or their mobile number.
The API always returns 200 with the same message, whether or not the details matched, so it can't be used to find out who works there. Show the message as it comes.
HR gets the request under **Employees › Mobile App Requests**. It is limited to 5 calls per IP every 15 minutes (429).

## 5. Forgot password (public)
`POST /api/mech/employee/password/forgot`

```json
{ "email": "ravi@mechsculpt.com", "company_id": 1, "reason": "optional note" }
```

`company_id` is optional. The behaviour matches Forgot PIN: always 200 with a generic message.

## 6. Change PIN (Bearer token)
`POST /api/mech/employee/pin/change`

```json
{ "current_pin": "1234", "new_pin": "5678", "confirm_pin": "5678" }
```

The PIN changes right away. All other devices are logged out, and the current token keeps working. The change is logged for HR.

| Status | When |
|---|---|
| 400 | New PIN isn't 4–8 digits, doesn't match the confirmation, or equals the current PIN |
| 400 | Current PIN is wrong (changed in 20.0.1.24.0, was 401) |
| 401 | The token is missing, invalid, expired or revoked |
| 409 | Another employee in the company already uses that PIN |
| 429 | 10 wrong current PINs in 15 minutes |

The success response contains `message`, `requestId`, `requestType`, `status` and `requestedAt`.

## 7. Account deletion request (Bearer token)
`POST /api/mech/employee/account/delete-request`

```json
{ "reason": "optional" }
```

This returns 200 with `requestId` and `status: "pending"`. If a request is already pending, it returns 409 with that request's details.
When HR approves it, the employee is archived, the PIN and app password are removed, and every token is revoked. After that, API calls return 401 or 403.

## 8. Job list (Bearer token)
`GET /api/mech/jobs?page=1&limit=20&partner_id=7`

`partner_id` is optional. Only job orders in the logged-in employee's company are returned, newest first. **From 20.0.1.20.0 only job numbers (accounts of a job number plan) whose status is Draft / In use are returned**; done jobs and accounts of other analytic plans are left out. The same filter applies to the search below and to `POST /api/mech/job_orders`.

```json
{ "job_orders": [ { "id": 12, "name": "JO-0012", "code": "JO12", "log_company_id": 1,
                    "partner_id": 7, "partner_name": "ACME", "date": "2026-11-20 10:15:00",
                    "location": "Pune, Maharashtra" } ],
  "count": 1, "pagination": { … } }
```

## 9. Job search (Bearer token)
`GET /api/mech/jobs/search?q=acme&page=1&limit=20`

This searches the job name, reference code, customer name and customer city. The response matches the job list and adds `"search": "acme"`.

## 10. Permission request (Bearer token)
`POST /api/mech/employee/permission-request`

```json
{ "date": "2026-11-27", "start_time": "14:00", "end_time": "15:30", "reason": "Bank work", "job_id": 12 }
```

- `date` is `YYYY-MM-DD`. `start_time` and `end_time` are `HH:MM` in 24-hour format, in the employee's own time zone. The end time must be later than the start time on the same day.
- `reason` and `job_id` are optional. `job_id` comes from the job list API (section 8). **From 20.0.1.15.0 the request is linked to the project of that job automatically** (the project whose Analytic Account is the job; timesheets must be allowed on it). The response and the requests list return `project_id` and `project_name`. Without `job_id`, or when the job has no such project, the company's default Permission / Break project is used. HR can still change the project before approving.

```json
{ "success": true, "statusCode": 200, "data": {
    "message": "Your permission request has been sent to HR",
    "requestId": 21, "requestType": "permission", "status": "pending",
    "requestedAt": "2026-11-27T08:40:00Z", "date": "2026-11-27",
    "startTime": "14:00", "endTime": "15:30", "hours": 1.5,
    "reason": "Bank work", "job_id": 12, "job_name": "JO-0012",
    "project_id": 8, "project_name": "JO-0012 Site Service",
    "hrNote": null, "processedAt": null } }
```

| Status | When |
|---|---|
| 400 | The date or a time is missing or in the wrong format, the end time isn't after the start time, or `job_id` isn't a number |
| 404 | Job not found, or it belongs to another company |
| 409 | The time overlaps another permission or break request that is pending or approved |

When HR approves, a timesheet is created for that date and number of hours, with **Type = Permission**.

## 11. Break request (Bearer token)
`POST /api/mech/employee/break-request`

This uses the same body, responses and errors as the permission request, but `requestType` is `"break"` and the timesheet type is **Break**.

## 11b. Contact HR (Bearer token) – new in 20.0.1.5.0
`POST /api/mech/employee/contact-hr`

```json
{ "reason": "Please share my salary certificate for the bank loan" }
```

`reason` is required, up to 1000 characters (`message` or `note` are also accepted). HR sees the request under **Employees › Mobile App Requests** (type **Contact HR**), writes the reply in the HR note and marks it done.

```json
{ "message": "Your request has been sent to HR",
  "requestId": 34, "requestType": "contact_hr", "status": "pending",
  "requestedAt": "2026-11-30T08:10:00Z",
  "reason": "Please share my salary certificate for the bank loan",
  "hrNote": null, "processedAt": null }
```

| Status | When |
|---|---|
| 400 | `reason` is missing or longer than 1000 characters |
| 401 | The token is missing, invalid or expired |

## 12. My requests (Bearer token)
`GET /api/mech/employee/requests?type=permission&status=pending&page=1&limit=20`

- `type` is optional: `permission`, `break`, `forgot_pin`, `forgot_password`, `change_pin` or `account_deletion`.
- `status` is optional: `pending`, `done` (approved) or `rejected`.
- The newest requests come first.

```json
{ "requests": [ { "requestId": 21, "requestType": "permission", "status": "done", "date": "2026-11-27",
                  "startTime": "14:00", "endTime": "15:30", "hours": 1.5, "hrNote": "Approved",
                  "processedAt": "2026-11-27T09:05:00Z", "...": "..." } ],
  "count": 1, "pagination": { … } }
```

Permission and break items include the time fields. Contact HR items include `reason`, `hrNote` (once processed) and `processedAt`. Other request types return only `requestId`, `requestType`, `status` and `requestedAt`. `type` also accepts `contact_hr`.

## 13. Work locations (Bearer token)
`GET /api/mech/work-locations?page=1&limit=20&q=pune`

`q` is optional and filters by name. Only work locations of the employee's company, or with no company, are returned.

```json
{ "work_locations": [ { "id": 3, "name": "Pune Workshop", "type": "office", "locationNumber": "PW-01",
                        "company_id": 1, "address_id": 9, "address": "Plot 12, MIDC, Pune, Maharashtra, 411026, India",
                        "latitude": 18.6298, "longitude": 73.7997 } ],
  "count": 1, "pagination": { … } }
```

`type` is `office`, `home` or `other`. `latitude` and `longitude` are null when the address has no coordinates.

## 14. Create CRM opportunity / RFQ (Bearer token) – new in 20.0.1.4.0
`POST /api/mech/crm/opportunity`

```json
{ "company_id": 1,
  "description": "SKY MARINE- Fabrication & Supply of Main Deck Frame As per Drg- 1 Set",
  "partner_id": 51,
  "contact_name": "Vignesh R",
  "phone": "98400 12345",
  "email": "vignesh.r@perungudihydraulics.com",
  "remarks": "Customer needs the quote by Friday. Site measurement done.",
  "attachments": [
    { "name": "Main-Deck-Frame-Drg.pdf", "data": "JVBERi0xLjcK…" },
    { "name": "Site-photo-01.jpg", "data": "data:image/jpeg;base64,/9j/4AAQ…" } ] }
```

| Field | Screen label | Rules |
|---|---|---|
| `company_id` | Company | Optional. Id from the company list (section 1). Defaults to the employee's company |
| `description` | Description | Required, up to 500 characters. Becomes the opportunity title |
| `partner_id` | Contact person (picked) | Optional. Contact id from the contact list (section 19) |
| `contact_name` | Contact person | Up to 128 characters. Required without `partner_id`. Not needed when `partner_id` is a person |
| `phone` | Phone | Digits, spaces, `+ - ( )`, 6–15 digits. Required without `partner_id`; with `partner_id`, phone **or** email |
| `email` | Email | Optional without `partner_id`; with `partner_id`, phone **or** email |
| `remarks` | Remarks | Optional, up to 2000 characters. Saved as the opportunity's internal notes |
| `attachments` | Images / documents | Optional, up to 10 files of 10 MB each. `data` is base64 or a `data:` URI |

- **Contact person** can be picked or typed:
  - **Picked from contacts (`partner_id`):** contact person, phone and email are filled from the contact. You only need to send `partner_id`, but any of the three you do send are used instead. If the contact is a company, the app must also send `contact_name`, the person you spoke to. As in the Odoo form, a different phone or email sent for a picked contact also **updates that contact in Odoo**.
  - **Typed (no `partner_id`):** for someone who isn't in Odoo yet. `contact_name` and `phone` are required. A new contact (an individual, in the opportunity's company) is created from `contact_name`, `phone` and `email`, linked to the opportunity, and returned in `partner`.
- **RFQ number** is not sent. It is generated by Odoo and returned as `rfq_sequence`.
- **RFQ number** is counted per company: `RFQ-<company prefix>-<yy>-<number>`, each company with its own counter.
- **RFQ deadline** is not sent on create. Odoo sets it to the creation date + **RFQ Deadline (Days)** from CRM settings (default 30) and returns it as `rfq_deadline`.
- **Submitted by** is not sent. It is the logged-in employee from the token. It is saved on the opportunity (**Submitted By (App)**) and in a chatter note.
- Allowed files: JPG, PNG, GIF, WebP, HEIC, BMP, PDF, DOC/DOCX, XLS/XLSX, CSV, TXT, DWG and DXF. A photo without a file name gets one from its type.
- You can also send the request as `multipart/form-data`: the same text fields as form fields, plus one `attachments` part for each file. This avoids base64 and uses about 25% less data.

The response is the full opportunity. Details (section 16) and update (section 17) return the same shape. `partner` is the picked or newly created contact.

New fields (20.0.1.5.0), also in every list item:

| Field | Meaning |
|---|---|
| `status` | `open`, `won` or `lost` |
| `isLost` | true when the opportunity is lost |
| `lostReason` | Why it was lost (null unless lost) |
| `is_sale_confirmed` | true when at least one sales order of the opportunity is confirmed |
| `rfq_deadline` | RFQ deadline, `YYYY-MM-DD` | `customer_name` is the customer company Odoo takes from the contact.

```json
{ "success": true, "statusCode": 200, "data": {
    "message": "RFQ RFQ/2026/0042 created successfully",
    "opportunity_id": 318, "rfq_sequence": "RFQ/2026/0042",
    "description": "SKY MARINE- Fabrication & Supply of Main Deck Frame As per Drg- 1 Set",
    "company_id": 1, "company_name": "MechSculpt",
    "partner": { "id": 51, "name": "Vignesh R", "displayName": "Perungudi Hydraulics, Vignesh R" },
    "customer_name": "Perungudi Hydraulics",
    "contact_name": "Vignesh R", "phone": "98400 12345",
    "email": "vignesh.r@perungudihydraulics.com",
    "stage": { "id": 1, "name": "New" }, "status": "open", "isWon": false, "isLost": false,
    "lostReason": null, "is_sale_confirmed": false, "rfq_deadline": "2026-12-27",
    "submitted_by": { "employee_id": 14, "employee_name": "Arun Kumar", "company_name": "MechSculpt" },
    "attachmentCount": 2,
    "createdAt": "2026-11-27T18:05:00Z", "updatedAt": "2026-11-27T18:05:00Z",
    "remarks": "Customer needs the quote by Friday. Site measurement done.",
    "canEdit": true, "isMine": true,
    "attachments": [
      { "id": 901, "name": "Main-Deck-Frame-Drg.pdf", "mimetype": "application/pdf", "size": 1468006,
        "url": "/api/mech/crm/opportunity/318/attachment/901" },
      { "id": 902, "name": "Site-photo-01.jpg", "mimetype": "image/jpeg", "size": 839680,
        "url": "/api/mech/crm/opportunity/318/attachment/902" } ] } }
```

| Status | When |
|---|---|
| 400 | A required field is missing or too long (without `partner_id`: contact person and phone), or the phone, email, `company_id` or a file is invalid (wrong type, over 10 MB, more than 10 files, bad base64) |
| 401 | The token is missing, invalid or expired |
| 403 | The employee is archived, or the API user has no access to the selected company |
| 404 | Company not found, or `partner_id` isn't a contact the app can use for that company |
| 503 | `crm.lead` has no `rfq_sequence` field (the RFQ sequence module is not installed) |

Nothing is saved when the request returns an error.

> **Which opportunities an employee can see and change (sections 15–18):** opportunities of the employee's own company, plus every opportunity that employee submitted. Open, won and lost opportunities are all returned. Won opportunities can be viewed but not updated. Lost ones can be updated, and a new `rfq_deadline` revives them (section 17). Anything outside this returns 404.

## 15. Opportunity list / search (Bearer token)
`GET /api/mech/crm/opportunities?page=1&limit=20&q=sky&mine=true&company_id=1&stage_id=2&status=open`

All filters are optional:
- `q` searches the RFQ number, description, contact person, email, phone, customer name and the linked contact's name.
- `mine=true` returns only the opportunities this employee submitted.
- `company_id` and `stage_id` filter by company and pipeline stage.
- `status` is `open`, `won` or `lost`. Without it, all three are returned (lost ones included).

The newest opportunities come first.

```json
{ "opportunities": [ { "opportunity_id": 318, "rfq_sequence": "RFQ/2026/0042",
      "description": "SKY MARINE- Fabrication & Supply of Main Deck Frame As per Drg- 1 Set",
      "company_id": 1, "company_name": "MechSculpt",
      "partner": { "id": 51, "name": "Vignesh R", "displayName": "Perungudi Hydraulics, Vignesh R" },
      "customer_name": "Perungudi Hydraulics",
      "contact_name": "Vignesh R", "phone": "98400 12345", "email": "vignesh.r@perungudihydraulics.com",
      "stage": { "id": 1, "name": "New" }, "status": "open", "isWon": false, "isLost": false,
      "lostReason": null, "is_sale_confirmed": false, "rfq_deadline": "2026-12-27",
      "submitted_by": { "employee_id": 14, "employee_name": "Arun Kumar", "company_name": "MechSculpt" },
      "attachmentCount": 2, "createdAt": "2026-11-27T18:05:00Z", "updatedAt": "2026-11-27T18:05:00Z" } ],
  "count": 1, "pagination": { … }, "search": "sky" }
```

List items don't include `remarks` or the file list. Use section 16 for those. An invalid `page`, `limit`, `company_id`, `stage_id` or `status` returns 400.

## 16. Opportunity details (Bearer token)
`GET /api/mech/crm/opportunity/318`

Use this to fill the edit screen. It returns the same data as the create response, with `message: "Opportunity details fetched successfully"`. `canEdit` is false once the opportunity is won. Returns 404 when the opportunity isn't found or the employee can't see it.

## 17. Update opportunity (Bearer token)
`POST /api/mech/crm/opportunity/318/update` (`PATCH` also works)

Send **only the fields that changed**. The fields and rules match create (section 14). Sending a field empty clears it, for example `"remarks": ""`.

```json
{ "phone": "044 2345 6789",
  "remarks": "Quote revised after site visit",
  "remove_attachment_ids": [902],
  "attachments": [ { "name": "Site-photo-02.jpg", "data": "data:image/jpeg;base64,/9j/4AAQ…" } ] }
```

- `partner_id` links a different contact, and Odoo fills in that contact's name, phone and email. Send `"partner_id": null` to unlink the contact. The typed contact details are kept.
- `remove_attachment_ids` takes ids from the `attachments` list in section 16. In multipart, send it as `"902,903"`.
- `attachments` adds new files, up to 10 per request, with the same types and size limit as create.
- The description and contact person can't be emptied, and the opportunity must keep a phone or an email.
- `rfq_deadline` (`YYYY-MM-DD`, today or later) changes the RFQ deadline. It can't be emptied or set in the past.
- **Reviving a lost opportunity:** sending a new `rfq_deadline` for a lost opportunity restores it and moves it to the **Qualified** stage. The response then has `"revived": true` and the message "… updated and moved back to Qualified".
- `company_id` can't be changed, because it decides the RFQ number. You may send the same value again.
- Every update is logged in the chatter as one note: which employee made it and each changed field with its **old → new** value (description, contact person, phone, email, remarks, contact, RFQ deadline, files added / removed).

The response is the full, updated opportunity, with `message: "RFQ RFQ/2026/0042 updated successfully"` and `revived` (true / false).

| Status | When |
|---|---|
| 400 | Nothing changed, a required field was emptied, a value or file is invalid, the company was changed, `rfq_deadline` is empty, in the past or not `YYYY-MM-DD`, or `remove_attachment_ids` isn't a list of numbers |
| 404 | The opportunity isn't found, the contact can't be used, or an id in `remove_attachment_ids` isn't on this opportunity |
| 409 | The opportunity is already won |

## 18. Open / download an attachment (Bearer token)
`GET /api/mech/crm/opportunity/318/attachment/901`

Use the `url` of an attachment from sections 14, 16 or 17, with the same `Authorization` header. It returns the file itself, not JSON, so it can be shown in the app. Add `?download=1` to get it as a download. Errors (401, 404) return the usual JSON.

## 19. Contacts for the "Contact person" picker (Bearer token)
`GET /api/mech/contacts?page=1&limit=20&q=vignesh&type=person&company_id=1`

These are Odoo contacts (`res.partner`). All filters are optional:
- `q` searches the name (including the customer company, e.g. "Perungudi Hydraulics, Vignesh R"), email, phone, mobile, reference and city.
- `type` is `person` or `company`.
- `company_id` is the company picked on the RFQ screen and defaults to the employee's company. Contacts of that company and contacts shared by all companies are returned.

Internal users and your own companies are never listed. The list is in name order.

```json
{ "contacts": [ { "id": 51, "name": "Vignesh R", "displayName": "Perungudi Hydraulics, Vignesh R",
                  "isCompany": false, "parent": { "id": 50, "name": "Perungudi Hydraulics" },
                  "function": "Purchase Manager", "email": "vignesh.r@perungudihydraulics.com",
                  "phone": "98400 12345", "city": "Chennai", "state": "Tamil Nadu", "company_id": null } ],
  "count": 1, "pagination": { … }, "search": "vignesh" }
```

`phone` is the contact's phone, or its mobile when there is no phone. When the user picks a contact, fill the Contact person, Phone and Email fields from it and send its `id` as `partner_id` (section 14).

`GET /api/mech/contacts/51` returns one contact as `{ "message": "...", "contact": { ... } }`, or 404.

| Status | When |
|---|---|
| 400 | Invalid `type`, `company_id`, `page` or `limit` |
| 404 | `company_id` isn't a company the app can use, or the contact isn't found |

## 20. Privacy policy + OT rules (public) – new in 20.0.1.6.0
`GET /api/mech/app/privacy-policy?company_id=1`

No login needed. The company is taken from the Bearer token when one is sent, else from `company_id`, else the main company.

```json
{ "message": "Privacy policy fetched successfully",
  "title": "Privacy Policy",
  "company": { "id": 1, "name": "MechSculpt" },
  "updatedAt": "2026-12-01T10:20:00Z",
  "sections": [
    { "key": "privacy_policy", "title": "Privacy Policy",      "content": "<h3>…</h3>…", "contentText": "…" },
    { "key": "ot_rules",       "title": "Overtime (OT) Rules", "content": "<h3>…</h3>…", "contentText": "…" } ],
  "content": "<both sections as one HTML>" }
```

- `content` is HTML (show it in a web view or an HTML widget). `contentText` is the same text without HTML.
- `updatedAt` changes whenever management edits the policy or the OT rules. Store it, and ask the user to read the policy again when it changes.
- A web page with the same text is at `/mobile/privacy-policy?company_id=1`. Use this link in the Play Store / App Store listing.

| Status | When |
|---|---|
| 400 | `company_id` isn't a number |
| 404 | The company isn't found |

Management edits the text in **Settings › General Settings › Mobile App**.

## 21. Account deletion instructions (public) – new in 20.0.1.6.0
`GET /api/mech/app/account-deletion?company_id=1`

The company is chosen the same way as in section 20.

```json
{ "message": "Account deletion instructions fetched successfully",
  "title": "Account Deletion Instructions",
  "company": { "id": 1, "name": "MechSculpt" },
  "updatedAt": "2026-12-01T10:20:00Z",
  "content": "<h3>Account Deletion Instructions</h3><ol>…</ol>…",
  "contentText": "…",
  "webUrl": "https://erp.example.com/mobile/account-deletion?company_id=1",
  "requestEndpoint": "/api/mech/employee/account/delete-request" }
```

`webUrl` is the public page that Google Play asks for ("Delete account URL"). The **Delete Account** button in the app still calls section 7.

## 22. Attendance – one day, against the working schedule (Bearer token) – new in 20.0.1.6.0
`GET /api/mech/employee/attendance/today` (optional `?date=2026-11-27`)

Each day is compared with the employee's **working schedule in effect on that date**. That is the schedule on the contract, normally the one generated from the company's shift lines (HRMS › Company › Work Schedule › Apply). If the schedule changed during the month, each day uses the schedule that applied on that day.

```json
{ "message": "Attendance fetched successfully",
  "employee": { "id": 7, "name": "Ravi", "company": { "id": 1, "name": "MechSculpt" }, "timezone": "Asia/Kolkata" },
  "today": "2026-12-02",
  "graceMinutes": 5,
  "attendance": {
    "date": "2026-11-03", "day": 3, "weekday": "Tuesday",
    "status": "late", "statusLabel": "Late", "color": "#D81B60", "backgroundColor": "#FCE4EC",
    "isToday": false, "isFuture": false,
    "schedule": { "calendarId": 5, "calendarName": "PT Mechsculpt - Working Schedule",
                  "isFlexible": false, "isWorkingDay": true, "shiftName": "Regular",
                  "start": "08:00", "end": "17:00",
                  "breaks": [ { "from": "12:00", "to": "13:00", "hours": 1.0 } ],
                  "scheduledHours": 8.0, "expectedHours": 8.0, "expectedHoursDisplay": "8:00" },
    "isWorkingDay": true, "isWeekend": false,
    "isPublicHoliday": false, "publicHolidayName": null,
    "onLeave": false, "leaves": [],
    "hasAttendance": true, "isCheckedIn": false, "missingCheckOut": false,
    "firstCheckIn": "08:15", "lastCheckOut": "17:00",
    "workedHours": 7.75, "workedHoursDisplay": "7:45",
    "isLate": true, "lateMinutes": 15,
    "isEarlyLeave": false, "earlyLeaveMinutes": 0,
    "isShortHours": true, "shortHours": 0.25, "shortHoursDisplay": "0:15",
    "extraHours": 0.0, "extraHoursDisplay": "0:00",
    "overtime": { "hours": 0.0, "approvedHours": 0.0, "entries": [] },
    "sessions": [ { "attendanceId": 88, "checkIn": "2026-11-03T02:45:00Z", "checkOut": "2026-11-03T11:30:00Z",
                    "checkInTime": "08:15", "checkOutTime": "17:00",
                    "workedHours": 7.75, "workedHoursDisplay": "7:45", "scheduledBreakHours": 1.0,
                    "isOpen": false, "missingCheckOut": false,
                    "checkInType": "office", "job_id": null, "job_name": null } ] },
  "legend": [ { "status": "present", "label": "Present", "color": "#2E7D32", "backgroundColor": "#E8F5E9" }, "…" ] }
```

### How the schedule is used

| Field | Meaning |
|---|---|
| `schedule.isWorkingDay` | The schedule has working hours that day. If not, the day is a week off. Week offs come from the schedule, not from a fixed weekday. |
| `schedule.shiftName` | The company shift line that covers this weekday (only for the company's generated schedule) |
| `schedule.start` / `end` / `breaks` | First start, last end and the gaps between the periods of the day (e.g. 08:00–12:00 + 13:00–17:00 → break 12:00–13:00) |
| `schedule.scheduledHours` | Hours in the schedule that day |
| `schedule.expectedHours` | Hours expected after deductions: 0 on a public holiday, week off or full-day leave. Morning/afternoon leave removes that part of the day, and hourly leave removes its hours. `null` for a flexible schedule. |
| `workedHours` | Check-in to check-out, minus the scheduled break when the session spans it (unless HR entered a break on the attendance). An open session today counts until now. |
| `isLate` / `lateMinutes` | First check-in is later than the shift start plus the grace minutes. After a morning leave, the afternoon start is used. |
| `isEarlyLeave` / `earlyLeaveMinutes` | Last check-out is earlier than the shift end minus the grace minutes |
| `isShortHours` / `shortHours` | Worked less than `expectedHours` by more than the grace minutes |
| `extraHours` | Worked more than `expectedHours`. On a week off or holiday, every hour worked is extra. |
| `overtime` | Overtime entries of the day from HRMS (not refused): `{ "id", "reference", "startTime", "endTime", "hours", "approvedHours", "state", "dayType", "isRunning", "reason", "jobNumber" }`. Overtime is recorded separately from check-ins, so `extraHours` and `overtime.hours` can differ. |

`graceMinutes` is set in **Settings › General Settings › Mobile App › Attendance Grace Time** (default 0).

Late, early leave and short hours are only checked once the day is closed (the employee has checked out). An open session today can already be late.

### Day status and colours

Paint the calendar cell with `backgroundColor` and the dot / text with `color`. Every response contains this list as `legend`.

| status | Label | color | backgroundColor | When |
|---|---|---|---|---|
| `present` | Present | `#2E7D32` | `#E8F5E9` | Worked the scheduled day, on time, full hours |
| `late` | Late | `#D81B60` | `#FCE4EC` | Checked in after shift start + grace |
| `short_hours` | Short Hours | `#6D4C41` | `#EFEBE9` | On time, but worked less than the expected hours |
| `checked_in` | Checked In | `#00897B` | `#E0F2F1` | Today, still checked in |
| `worked_on_off_day` | Worked on Off Day | `#283593` | `#E8EAF6` | Attendance on a week off, public holiday or full-day leave |
| `half_day_leave` | Half-day Leave | `#F9A825` | `#FFF8E1` | Approved half-day or hourly leave (with or without attendance) |
| `leave` | On Leave | `#EF6C00` | `#FFF3E0` | Approved full-day leave, no attendance |
| `public_holiday` | Public Holiday | `#6A1B9A` | `#F3E5F5` | Public holiday, no attendance |
| `weekend` | Week Off | `#757575` | `#F5F5F5` | No working hours in the schedule that day |
| `absent` | Absent | `#C62828` | `#FFEBEE` | Past scheduled working day with no attendance and no leave |
| `not_checked_in` | Not Checked In | `#1565C0` | `#E3F2FD` | Today, a working day, not checked in yet |
| `no_schedule` | No Fixed Schedule | `#78909C` | `#ECEFF1` | Flexible schedule (no set hours), no attendance |
| `upcoming` | Upcoming | `#9E9E9E` | `#FFFFFF` | Future working day |
| `not_joined` | Before Joining | `#BDBDBD` | `#FAFAFA` | Before the employee's first contract date |

A day has one status, but the flags (`isLate`, `isEarlyLeave`, `isShortHours`, `missingCheckOut`) can be true together. For example, a late day can also be short.

| Status | When |
|---|---|
| 400 | `date` isn't `YYYY-MM-DD` |
| 401 / 403 | The token is missing, invalid or expired, or the employee is archived |

## 23. Attendance – month, against the working schedule (Bearer token) – new in 20.0.1.6.0
`GET /api/mech/employee/attendance/monthly?month=2026-11`

Use `month=YYYY-MM`, or `year=2026&month=11`. Without them, the current month is returned. You can look up to 36 months back and 12 months ahead. Future days already show the schedule, holidays, approved leave and week offs.

```json
{ "message": "Monthly attendance fetched successfully",
  "employee": { "…": "…" },
  "month": "2026-11", "monthLabel": "November 2026",
  "startDate": "2026-11-01", "endDate": "2026-11-30", "today": "2026-12-02",
  "firstWeekday": 6, "previousMonth": "2026-10", "nextMonth": "2026-12",
  "graceMinutes": 5,
  "schedules": [ { "calendarId": 5, "calendarName": "PT Mechsculpt - Working Schedule",
                   "isFlexible": false, "isCompanySchedule": true,
                   "hoursPerWeek": 45.0, "hoursPerDay": 8.0,
                   "fromDate": "2026-11-01", "toDate": "2026-11-30",
                   "shifts": [ { "name": "Regular",  "days": "Mon-Fri", "start": "08:00", "end": "17:00",
                                 "breakFrom": "12:00", "breakTo": "13:00", "hoursPerDay": 8.0 },
                               { "name": "Saturday", "days": "Sat", "start": "08:00", "end": "13:00",
                                 "breakFrom": null, "breakTo": null, "hoursPerDay": 5.0 } ] } ],
  "summary": {
    "presentDays": 22, "absentDays": 1, "leaveDays": 1.5, "halfDayLeaves": 1,
    "publicHolidays": 1, "weekOffs": 4, "scheduledWorkingDays": 25, "workedOnOffDays": 1,
    "lateDays": 3, "lateMinutes": 41, "earlyLeaveDays": 1, "earlyLeaveMinutes": 120,
    "shortHoursDays": 2, "missingCheckOutDays": 0,
    "expectedHours": 186.0, "expectedHoursDisplay": "186:00", "expectedHoursToDate": 186.0,
    "workedHours": 183.5, "workedHoursDisplay": "183:30",
    "shortHours": 2.25, "shortHoursDisplay": "2:15",
    "extraHours": 4.5, "extraHoursDisplay": "4:30",
    "overtimeHours": 4.0, "overtimeApprovedHours": 4.0,
    "statusCounts": { "present": 18, "late": 3, "…": 0 } },
  "days": [ { "date": "2026-11-01", "status": "weekend", "…": "same as section 22" }, "…" ],
  "legend": [ "…" ] }
```

- `schedules` lists the working schedules used in the month, with the company shift lines when the schedule is the company's generated one. Use it for a header like "Mon–Fri 08:00–17:00".
- `expectedHoursToDate` counts only days up to today, so you can show "worked X of Y hours so far".
- `firstWeekday` is the weekday of the 1st (0 = Monday … 6 = Sunday). Use `previousMonth` and `nextMonth` for the arrows.

| Status | When |
|---|---|
| 400 | `month` / `year` is invalid, or out of the allowed range |
| 401 / 403 | The token is missing, invalid or expired |

## 24. App version check (public, Bearer optional) – new in 20.0.1.6.0
`GET /api/mech/app/version?platform=android&version=1.4.0&build=40`

Call this when the app starts. `platform` is `android` or `ios`. Send `build` (Android versionCode / iOS build number), `version`, or both. When `build` is sent, it is used for the comparison.

```json
{ "message": "A mandatory update is available. Please update the app to continue",
  "platform": "android", "yourVersion": "1.4.0", "yourBuild": 40,
  "updateAvailable": true, "forceUpdate": true,
  "latest": { "id": 6, "platform": "android", "version": "1.5.1", "buildNumber": 46,
              "releaseDate": "2026-12-01", "releaseNotes": "Attendance calendar\nBug fixes",
              "forceUpdate": false, "minSupportedBuild": 42,
              "storeUrl": "https://play.google.com/store/apps/details?id=com.mechsculpt.ess" },
  "changes": [ { "…": "every published release newer than yours, newest first" } ],
  "current": { "…": "the release you are on, or null" },
  "checkedAt": "2026-12-02T01:50:00Z" }
```

- `updateAvailable` is true when a published release has a higher build (or version).
- `forceUpdate` is true when any newer release is marked **Mandatory Update**, or your build is below the latest release's `minSupportedBuild`. Show a dialog that can't be closed, with an Update button that opens `latest.storeUrl`.
- Otherwise, when `updateAvailable` is true, show a dialog the user can skip.
- With no published release, `latest` is null and both flags are false.
- When a Bearer token is sent, the platform, version and build are saved on the employee (**Mobile App** tab), so HR can see who uses an old build.

| Status | When |
|---|---|
| 400 | Invalid `platform`, both `version` and `build` missing, `version` not like `1.4.2`, or `build` not a number |

Releases are added in **Employees › Configuration › Mobile App Versions** (or **Settings › General Settings › Mobile App › Manage Versions**). Only **published** releases are sent to the app.

## 25. App release history (public) – new in 20.0.1.6.0
`GET /api/mech/app/versions?platform=android&page=1&limit=20`

`platform` is optional. Returns published releases, newest first: `{ "versions": [ { …same as latest… } ], "count", "pagination" }`.

---

# New in 20.0.1.7.0 – Leave, Overtime, Payslips and My Profile screens

Everything below needs `Authorization: Bearer <accessToken>` (employee login token), except section 48 (public).
All screens show the header line `Arun Kumar · EMP-0142`: every summary returns it as `employee.subtitle`
(`employee.code` is the HRMS **Employee No.**, else the registration number, else the badge ID).

Display strings are ready to show as they come (`"4h 10m"`, `"6:00 – 6:40 PM"`, `"₹3,32,350"`,
`"Thu 12 – Fri 13 Nov"`), and the raw values are sent next to them.

**Status pills**: every request has `status`, `statusLabel`, `statusColor` (text) and `statusBackgroundColor`.

| status | Label | color | backgroundColor |
|---|---|---|---|
| `pending` | Pending | `#B45309` | `#FEF3C7` |
| `approved` | Approved | `#15803D` | `#DCFCE7` |
| `rejected` | Rejected | `#B91C1C` | `#FEE2E2` |
| `cancelled` (leave) | Withdrawn | `#6B7280` | `#F3F4F6` |
| `draft` (overtime) | Not submitted | `#6B7280` | `#F3F4F6` |

**PDF routes** (download icons) return the file itself, not JSON. They open inline; add `?download=1` to get an attachment. Errors still come back as JSON.
**E-mail routes** (send icons) send the PDF to the e-mail saved on the employee: the work email, or the private email if there is no work email. Send `"send_to": "private"` to use the private email. The app can't type an address. The reply shows the address masked (`a***@mechsculpt.com`). Each employee can send 10 e-mails per hour (429 after that).

## Leave screen

### 26. Leave balance card
`GET /api/mech/leave/balance` (optional `?date=2026-12-31` for a balance on another date)

```json
{ "message": "Leave balance fetched successfully",
  "employee": { "id": 14, "name": "Arun Kumar", "code": "EMP-0142", "subtitle": "Arun Kumar · EMP-0142",
                "jobTitle": "Service Engineer", "department": "Field Service", "company": { "id": 1, "name": "MechSculpt" } },
  "today": "2026-12-05", "date": "2026-12-05",
  "availableDays": 23, "usedDays": 12, "totalDays": 35,
  "availableLabel": "days available", "usedLabel": "12 of 35 used this year", "hoursPerDay": 8,
  "types": [
    { "id": 3, "name": "Casual leave", "code": "CL", "iconKey": "casual", "color": 11, "colorHex": "#9365B8",
      "unit": "day", "total": 12, "used": 6, "left": 6, "approvedUsed": 4, "pending": 2, "leftApprovedOnly": 8,
      "leftPercent": 50, "display": "6 / 12 left", "leftDays": 6, "totalDays": 12, "usedDays": 6,
      "expiresOn": "31/12/2026", "expiringAmount": 6, "allowsNegative": false } ] }
```

- One tile per time type that needs an allocation and has days allocated (types marked **Hide On Dashboard** are left out).
- `left` = what the employee can still request (pending requests already deducted), `used` = approved + pending, `leftPercent` = the progress bar.
- `iconKey` is `casual`, `sick`, `earned`, `comp_off`, `parental`, `unpaid` or `other` (taken from the type name). `colorHex` is the type's colour in Odoo.
- Types allocated in hours have `"unit": "hour"`. The day totals at the top convert them with the employee's hours per day.

### 27. Leave types (Apply leave form)
`GET /api/mech/leave/types?date_from=2026-12-12&date_to=2026-12-13` (dates optional, default today)

```json
{ "types": [ { "id": 3, "name": "Casual leave", "iconKey": "casual", "colorHex": "#9365B8",
      "requestUnit": "half_day", "allowedDurations": ["full", "am", "pm"], "unit": "day",
      "requiresAllocation": true, "supportDocument": false, "isUnpaid": false, "validationType": "manager",
      "available": true, "balance": { "…": "same as a tile in section 26" } } ],
  "count": 4,
  "durationLabels": { "full": "Full day", "am": "First half (morning)", "pm": "Second half (afternoon)", "specific": "Custom hours" } }
```

`available` is false when the type needs an allocation and none covers the dates. `supportDocument: true` means a document (for example a medical certificate) must be attached (section 29).

### 28. Preview (duration + balance before submitting)
`POST /api/mech/leave/preview`. The body is the same as Apply (section 29), without files.

```json
{ "type": { "id": 3, "name": "Casual leave", "…": "…" }, "dateFrom": "2026-11-12", "dateTo": "2026-11-13",
  "requestDuration": "full", "numberOfDays": 2, "numberOfHours": 16, "durationDisplay": "2 days",
  "dateRangeDisplay": "Thu 12 – Fri 13 Nov",
  "balance": { "unit": "day", "total": 12, "available": 8, "requested": 2, "after": 6, "display": "6 day(s) left after this request" },
  "supportDocumentRequired": false, "warnings": [], "errors": [], "canSubmit": true }
```

The duration counts the employee's working schedule: week offs and public holidays are left out. `errors` lists what would block the request: not enough balance, an overlap with another leave, a mandatory day, or no working hours on those dates.

### 29. Apply leave
`POST /api/mech/leave/apply`

```json
{ "leave_type_id": 3, "date_from": "2026-11-12", "date_to": "2026-11-13",
  "duration": "full", "reason": "Family function",
  "attachments": [ { "name": "medical.pdf", "data": "JVBERi0…" } ] }
```

| Field | Rules |
|---|---|
| `leave_type_id` | Required. Id from section 27 |
| `date_from` / `date_to` | `YYYY-MM-DD`. `date_to` defaults to `date_from`. The start can be up to 90 days back and one year ahead |
| `duration` | `full` (default), `am` (first half), `pm` (second half) or `specific` (custom hours). Half days and hours are allowed only for a single day, and only when the type allows it (`allowedDurations`) |
| `start_time` / `end_time` | `HH:MM`, required for `specific` |
| `reason` | Optional, up to 1000 characters |
| `attachments` | Required when the type has `supportDocument`. Same format and limits as CRM files (section 14). Multipart works too |

The response has `message`, `request` (the request as in section 31) and `balance` (refreshed card, section 26).
The request is **not** approved automatically. It waits for the approver of the time type (time off approver and/or HR), as if the employee had created it in Odoo. Only types set to **No validation** are approved at once.

| Status | When |
|---|---|
| 400 | A field is missing or invalid, a document is required, not enough balance, overlap with another leave, mandatory day, or no working hours |
| 404 | Leave type not found, or not available for the employee's company |

### 30. My requests
`GET /api/mech/leave/requests?status=pending&year=2026&page=1&limit=20`

- `status`: `all` (default), `pending`, `approved`, `rejected` or `cancelled`.
- `year`: defaults to the current year. `year=all` returns every year. A request is included when its dates touch that year.

```json
{ "requests": [ {
      "id": 812, "type": { "id": 3, "name": "Casual leave", "iconKey": "casual", "colorHex": "#9365B8" },
      "status": "pending", "statusLabel": "Pending", "statusColor": "#B45309", "statusBackgroundColor": "#FEF3C7",
      "state": "confirm", "dateFrom": "2026-11-12", "dateTo": "2026-11-13", "requestDuration": "full",
      "hourFrom": null, "hourTo": null, "numberOfDays": 2, "numberOfHours": 16,
      "durationDisplay": "2 days", "dateRangeDisplay": "Thu 12 – Fri 13 Nov",
      "title": "Thu 12 – Fri 13 Nov · 2 days", "reason": "Family function",
      "appliedOn": "2026-11-10", "appliedDisplay": "Applied 10 Nov", "subtitle": "Family function · Applied 10 Nov",
      "canWithdraw": true, "attachmentCount": 0, "createdAt": "2026-11-10T05:12:00Z" } ],
  "count": 1, "pagination": { "…": "…" }, "year": 2026, "status": "pending",
  "counts": { "all": 4, "pending": 1, "approved": 2, "rejected": 1, "cancelled": 0 },
  "thisYearCount": 4, "thisYearLabel": "4 this year",
  "filters": [ { "key": "all", "label": "All" }, { "key": "pending", "label": "Pending" },
               { "key": "approved", "label": "Approved" }, { "key": "rejected", "label": "Rejected" } ] }
```

Show the **Withdraw request** button when `canWithdraw` is true.

### 31. One leave request
`GET /api/mech/leave/requests/812`

This returns the list item plus `approver`, `validationType`, `firstApprovedBy`, `secondApprovedBy`, `updatedAt` and `attachments` (`[{ "id", "name", "mimetype", "size", "url" }]`). Returns 404 when the request isn't the employee's own.

### 32. Withdraw request
`POST /api/mech/leave/requests/812/withdraw` with an optional body `{ "reason": "Plan changed" }`

Only pending requests (`canWithdraw`) can be withdrawn. The request is cancelled (status `cancelled`, label **Withdrawn**) and stays in the history, with a note in Odoo. The response contains `request` and the refreshed `balance`. Returns 409 for approved, refused or already withdrawn requests: an approved leave has to be cancelled by HR.

### 33. Supporting document
`GET /api/mech/leave/requests/812/attachment/901` (`?download=1` optional). Returns the file.

### 34. Leave statement (balance card icons)
`GET /api/mech/leave/statement/download?year=2026` returns a PDF: balance per type and every request of the year.
`POST /api/mech/leave/statement/email` with body `{ "year": 2026, "send_to": "work" }` returns `{ "message": "Your leave statement has been sent to a***@mechsculpt.com", "sentTo": "a***@mechsculpt.com", "year": 2026 }`.

## Overtime screen

Period filters for sections 35, 36 and 40: `days=30` (default, "Last 30 days"), or `month=2026-11`, or `date_from` + `date_to` (at most one year). They filter on the overtime date.

### 35. Overtime summary (the whole screen)
`GET /api/mech/overtime/summary?days=30`

```json
{ "message": "Overtime summary fetched successfully",
  "employee": { "…": "…", "subtitle": "Arun Kumar · EMP-0142" },
  "period": { "label": "Last 30 days", "dateFrom": "2026-11-06", "dateTo": "2026-12-05" },
  "summary": { "requestedHours": 4.17, "requestedDisplay": "4h 10m",
               "approvedHours": 3.17, "approvedDisplay": "3h 10m",
               "pendingHours": 0.0, "pendingDisplay": "0h",
               "rejectedHours": 1.0, "rejectedDisplay": "1h 00m",
               "requestCount": 3, "caption": "overtime requested" },
  "approver": { "id": 9, "name": "Priya Shankar" }, "approverLabel": "Approver · Priya Shankar",
  "paymentNote": "Approved overtime is paid with next month's salary",
  "requests": [ {
      "id": 77, "reference": "OT/2026/00077", "date": "2026-11-05", "dateDisplay": "Thu, 5 Nov",
      "start": "2026-11-05T12:30:00Z", "end": "2026-11-05T13:10:00Z", "startTime": "18:00", "endTime": "18:40",
      "endsNextDay": false, "timeRangeDisplay": "6:00 – 6:40 PM", "subtitle": "6:00 – 6:40 PM · Guindy site",
      "hours": 0.67, "hoursDisplay": "40m", "approvedHours": 0.67, "approvedHoursDisplay": "40m",
      "status": "approved", "statusLabel": "Approved", "statusColor": "#15803D", "statusBackgroundColor": "#DCFCE7",
      "state": "approved", "dayType": "normal", "dayTypeLabel": "Working day",
      "site": "Guindy site", "reason": "Pump commissioning", "refuseReason": null,
      "job": { "id": 12, "name": "JO-0012" }, "task": null, "isRunning": false, "source": "app",
      "monthlyList": null, "canWithdraw": false, "createdAt": "2026-11-05T13:15:00Z" } ],
  "count": 3, "hasMore": false, "rulesEndpoint": "/api/mech/app/privacy-policy" }
```

- `requestedHours` adds up the hours of every request in the period. `approvedHours` counts the **approved** hours, which the approver can lower. `pendingHours` covers draft and submitted requests, `rejectedHours` refused ones.
- `subtitle` is the time, then the refusal reason for a refused request (for example "Not pre-approved"), else the site, else the job, else the reason.
- `paymentNote` can be changed with the system parameter `jwt_provider2.overtime_payment_note`.
- At most 100 requests are included. When `hasMore` is true, use section 36.

### 36. Overtime requests (paginated)
`GET /api/mech/overtime/requests?status=pending&page=1&limit=20` (`status`: `all`, `draft`, `pending`, `approved`, `rejected`; period filters optional, default all dates). The items match section 35.
`GET /api/mech/overtime/requests/77` returns one request plus `approver`.

### 37. Request overtime
`POST /api/mech/overtime/request`

```json
{ "date": "2026-11-05", "start_time": "18:00", "end_time": "18:40",
  "site": "Guindy site", "reason": "Pump commissioning", "job_id": 12, "task_id": 340, "submit": true }
```

| Field | Rules |
|---|---|
| `date` | `YYYY-MM-DD`, from 62 days back to 31 days ahead (so overtime can be requested before it's worked) |
| `start_time` / `end_time` | `HH:MM` in the employee's time zone. An end time before the start time means the next day (22:00 – 01:30). At most 16 hours |
| `site` | Optional, up to 128 characters (shown on the card) |
| `reason` | Optional, up to 500 characters (Work done) |
| `job_id` | Optional. Id from the job list (section 8). It is used for the overtime timesheet, so send it whenever the work was on a job |
| `task_id` | Optional. Id from section 38. It must belong to the job |
| `submit` | Default true: sent for approval at once. `false` saves a draft |

The response has `message`, `request` (as in section 35) and `approver`. The day type (working day, Sunday, public holiday) is set by Odoo.

| Status | When |
|---|---|
| 400 | Invalid date or time, too long, too old or too far ahead |
| 404 | Job or task not found |
| 409 | It overlaps another overtime entry, or that month's overtime list has already been sent for approval |

### 38. Tasks of a job (optional form field)
`GET /api/mech/overtime/tasks?job_id=12&q=pump&page=1&limit=20` returns `{ "tasks": [ { "id", "name", "project", "stage" } ], "count", "pagination", "job" }`.

### 39. Withdraw overtime
`POST /api/mech/overtime/requests/77/withdraw`

A draft or submitted request can be withdrawn until its month's overtime list is sent for approval (`canWithdraw`). The request is deleted. The response is `{ "message", "id", "reference" }`, and 409 is returned when it can no longer be withdrawn.

### 40. Overtime statement (card icons)
`GET /api/mech/overtime/statement/download?days=30` returns a PDF: totals and every request of the period.
`POST /api/mech/overtime/statement/email` with body `{ "days": 30, "send_to": "work" }` (or `month`, or `date_from` + `date_to`).

## Payslips screen

Only the employee's own payslips that are **validated or paid** are returned. Refund payslips are left out.

### 41. Payslip summary (Latest payslip + financial year)
`GET /api/mech/payslips/summary` (optional `?fy=2025` for the financial year that starts in 2025)

```json
{ "message": "Payslip summary fetched successfully",
  "employee": { "…": "…" }, "currency": { "code": "INR", "symbol": "₹" },
  "latest": { "id": 455, "reference": "SLIP/2026/0455", "name": "Salary Slip - Arun Kumar - October 2026",
      "month": 10, "year": 2026, "monthLabel": "October", "periodLabel": "Oct 2026",
      "dateFrom": "2026-10-01", "dateTo": "2026-10-31",
      "creditedOn": "2026-10-31", "creditedDisplay": "Credited 31 Oct",
      "netPay": { "amount": 48250.0, "display": "₹48,250" }, "grossPay": { "amount": 56400.0, "display": "₹56,400" },
      "state": "paid", "status": "paid",
      "downloadUrl": "/api/mech/payslips/455/download", "emailUrl": "/api/mech/payslips/455/email",
      "caption": "Net pay · credited 31 Oct · emailed to you on payday" },
  "financialYear": { "label": "FY 2026–27", "title": "This financial year · FY 2026–27",
      "dateFrom": "2026-04-01", "dateTo": "2027-03-31", "startYear": 2026, "payslipCount": 7,
      "netPaid": { "amount": 332350.0, "display": "₹3,32,350" },
      "grossPaid": { "amount": 394800.0, "display": "₹3,94,800" },
      "incomeTax": { "amount": 12404.0, "display": "₹12,404" },
      "pfSaved": { "amount": 21840.0, "display": "₹21,840" },
      "pfEmployee": { "…": "…" }, "pfEmployer": { "…": "…" } },
  "years": [2026, 2025] }
```

- `latest` is null when the employee has no validated payslip yet. The **Download** and **Email** buttons use `latest.id` (sections 44 and 45).
- `creditedOn` is the payment date of the payslip, else the **PAY DAY** printed on the company salary slip (Company › Pay Day).
- The financial year follows the company's fiscal year (Accounting settings). Without accounting, it is April–March for an Indian company and January–December elsewhere.
- **Income tax** and **PF saved** add up payslip lines whose salary rule has **Salary Slip Row** = Income Tax Retention / Employee CPF (Employer CPF for the employer share), or whose rule code is in the system parameters `jwt_provider2.payslip_tax_codes` (default `TDS,INCOME_TAX,IT,ITAX`), `jwt_provider2.payslip_pf_codes` (default `PF,EPF,PFE,PF_EMP,EMP_PF,EE_PF`) and `jwt_provider2.payslip_pf_employer_codes`. Set `jwt_provider2.payslip_pf_include_employer` = `1` to include the employer share in `pfSaved`.
- Amounts in INR use lakh grouping (`₹3,32,350`). Paise are shown only when they aren't zero.

### 42. All payslips (year dropdown)
`GET /api/mech/payslips?year=2026&page=1&limit=20`

`year` defaults to the latest year that has a payslip, and `year=all` returns every year. The response is `{ "payslips": [ …same as latest… ], "count", "pagination", "year": 2026, "years": [2026, 2025], "currency" }`, newest first. Fill the dropdown from `years`.

### 43. One payslip
`GET /api/mech/payslips/455`

This returns the list item plus `currency`, `earnings`, `deductions`, `employerContributions` (each `[{ "code", "name", "amount", "amountDisplay" }]`), `totalDeductions`, `incomeTax`, `pfEmployee`, `pfEmployer`, `daysWorked`, `structure` and `company`. Lines hidden from the payslip, or set to **Do not print** on the salary slip, are left out.

### 44. Download payslip
`GET /api/mech/payslips/455/download` (`?download=1` optional) returns the PDF in the company salary slip format (paseo_ms_hrms), named like `Payslip-Oct-2026-EMP-0142.pdf`.

### 45. E-mail payslip
`POST /api/mech/payslips/455/email` with body `{ "send_to": "work" }` (optional) returns `{ "message": "Your payslip for October 2026 has been sent to a***@mechsculpt.com", "sentTo": "a***@mechsculpt.com", "payslipId": 455 }`.

| Status | When |
|---|---|
| 400 | No e-mail address is saved on the employee |
| 404 | The payslip isn't the employee's own, or isn't validated |
| 429 | More than 10 e-mails in an hour |
| 503 | The salary slip report is missing |

## My Profile screen

### 46. Profile (extended)
`GET /api/mech/employee/profile` returns everything it returned before, plus:

```json
{ "header": { "name": "Arun Kumar", "role": "Service Engineer · Field Service", "code": "EMP-0142", "isActive": true },
  "workDetails": {
    "company": { "id": 1, "name": "MechSculpt", "city": "Chennai", "display": "MechSculpt · Chennai" },
    "department": { "id": 4, "name": "Field Service" },
    "reportsTo": { "id": 7, "name": "Ravi Shankar", "jobTitle": "Service Manager", "display": "Ravi Shankar · Service Manager" },
    "shift": { "display": "9:00 AM – 6:00 PM · Mon–Sat", "isFlexible": false, "calendarName": "MechSculpt - Working Schedule",
               "days": [ { "weekday": "Mon", "isWorkingDay": true, "start": "09:00", "end": "18:00", "hours": 8.0, "shiftName": "Regular" } ] },
    "baseLocation": { "id": 3, "name": "MechSculpt Office, Chennai" },
    "dateOfJoining": { "date": "2021-07-12", "display": "12 Jul 2021 · 6th year", "completedYears": 5, "serviceYear": "6th year" } },
  "contact": { "mobile": "+91 98765 43142", "mobileMasked": "+91 98••• ••142", "workPhone": null, "workEmail": "arun@mechsculpt.com" },
  "preferences": { "notificationsEnabled": true, "language": "en_US", "languageName": "English" },
  "support": { "label": "HR Desk", "contactHrEndpoint": "/api/mech/employee/contact-hr", "email": "hr@mechsculpt.com", "phone": null },
  "links": { "payslips": "/api/mech/payslips/summary", "privacyPolicy": "/mobile/privacy-policy?company_id=1",
             "termsOfUse": "/mobile/terms-of-use?company_id=1", "accountDeletion": "/api/mech/employee/account/delete-request",
             "logout": "/api/mech/employee/logout" } }
```

The shift comes from the working schedule in effect this week (the same one the attendance calendar uses). Consecutive days with the same hours are grouped. The date of joining is the first contract date.

### 47. Preferences (Notifications switch, Language)
`GET /api/mech/employee/preferences` returns `{ "notificationsEnabled", "language", "languageName", "languages": [ { "code": "en_US", "name": "English (US)", "shortName": "English" } ] }`.
`POST /api/mech/employee/preferences` (`PATCH` also works) with body `{ "notifications_enabled": false, "language": "ta_IN" }`. Send one or both. Only active Odoo languages are accepted. HR sees the values on the employee's **Mobile App** tab.

### 48. Terms of use (public)
`GET /api/mech/app/terms-of-use?company_id=1` works like the privacy policy (section 20): `{ "title", "company", "updatedAt", "content", "contentText", "webUrl" }`. The web page is at `/mobile/terms-of-use?company_id=1`. Management edits the text in **Settings › General Settings › Mobile App › Terms of Use**.

Help & support uses Contact HR (section 11b), Delete account uses section 7, Sign out uses the logout route and the version check uses section 24.

### Odoo setup for these screens
- **Leave**: time types (Time Off › Configuration) with **Selectable in Time Off** on, allocations validated for the employee, and the time off approver on the employee (Work Information tab). For types where **Supporting Document Expected** is on, the app has to attach a file.
- **Overtime**: Company › HRMS › **Overtime Approver**. The approver can lower the approved hours and fill in **Refusal Reason** (shown in the app) before refusing. New fields on the overtime request: **Site / Location** and **Refusal Reason** (paseo_ms_hrms 20.0.1.3.0).
- **Payslips**: payslips must be validated or paid. Tag the TDS and PF salary rules with a **Salary Slip Row**, or use the rule codes above.
- **E-mail**: an outgoing mail server, and a company e-mail as the sender.


---

### Unchanged
These routes are unchanged: `POST /api/mech/employee/login` (PIN), `GET /api/mech/employee/profile`, `POST /api/mech/employee/logout` and `POST /api/mech/job_orders` (old job list, kept for older app builds).

---

## Automatic lost (Odoo, daily) – new in 20.0.1.5.0

A daily scheduled action (**CRM: mark opportunities lost after the RFQ deadline**) looks at open opportunities whose RFQ deadline is before today, with no confirmed sales order:

- **No quotation** (cancelled ones don't count): marked lost with reason **RFQ deadline passed without quotation**.
- **Every open quotation is past its expiration date:** marked lost with reason **Quotation expired**. The chatter note lists each quotation and its expiration date.
- A quotation that is still valid, or has no expiration date, keeps the opportunity open.

The chatter note explains the reason, and the lost banner shows it on the form. To bring one back from the app, send a new `rfq_deadline` (section 17).

---

# New in 20.0.1.8.0 – MechSculpt hand-off of 7 Dec 2026 (section B)

Base path stays `/api/mech` and the response shape stays `{ "success", "statusCode", "data" }`.
Where the hand-off proposed a `/api/v1/...` route that already exists here, the existing route got the
extra fields instead of a new route (mapping in the table below).

| Hand-off (B) | Here |
|---|---|
| POST /auth/login-pin | `POST /api/mech/employee/login` – new `employee` block |
| POST /auth/login-email | `POST /api/mech/employee/login/email` – new `employee` block |
| GET /me/avatar | **new** `GET /api/mech/employee/avatar` |
| PUT /me/language | `POST/PATCH/PUT /api/mech/employee/preferences`, alias **new** `PUT /api/mech/employee/language` |
| GET /app/version | `GET /api/mech/app/version` – new `currentVersion`, `latestVersion`, `minRequired`, `releaseNotes[]` |
| POST /account/deletion-request | `POST /api/mech/employee/account/delete-request` – new `requestRef`, `slaWorkingDays`, `expectedBy` |
| GET /home | **new** `GET /api/mech/home` |
| GET /notices/unread-count | **new** `GET /api/mech/notices/unread-count` |
| GET /crm/rfqs/stage-counts | **new** `GET /api/mech/crm/opportunities/stage-counts?month=2026-11` |
| GET /crm/rfqs?month=&stage=&q=&page= | `GET /api/mech/crm/opportunities` – new `stage` and `month` filters, new row fields |
| GET /crm/rfqs/{id} | `GET /api/mech/crm/opportunity/{id}` – new `editable`, `locked_reason`, `approval`, `rejection`, `lost`, `extension`, attachment links |
| POST /crm/rfqs | `POST /api/mech/crm/opportunity` – now starts as **Submitted**; deadline = creation + 7 days |
| PUT /crm/rfqs/{id} | `POST/PATCH/PUT /api/mech/crm/opportunity/{id}/update` – approved → submitted (re-approval) |
| POST /crm/rfqs/{id}/resubmit | **new** `POST /api/mech/crm/opportunity/{id}/resubmit` |
| POST /crm/rfqs/{id}/deadline-extension | **new** `POST /api/mech/crm/opportunity/{id}/deadline-extension` |
| POST /attachments | not added: files are added with the CRM update (`attachments`, section 17) |
| GET /attachments/{id} | **new** `GET /api/mech/attachments/{id}` |
| GET /attachments/{id}/preview | **new** `GET /api/mech/attachments/{id}/preview` |
| GET /attachments/{id}/content | **new** `GET /api/mech/attachments/{id}/content` (Bearer or signed `download_url`) |
| POST /devices | **new** `POST /api/mech/devices` (+ `POST /api/mech/devices/unregister`) |
| GET /notifications?page= | **new** `GET /api/mech/notifications` (+ `/{id}/read`, `/read-all`) |
| PUSH rfq_rejected | sent when the RFQ approver rejects an RFQ in Odoo |
| GET /overtime | `GET /api/mech/overtime/summary` (and requests) – `approver` = reporting manager |
| GET /expenses/summary | `GET /api/mech/expenses` (existing, now Bearer token) – new `approver {name, team}`, `period.label`, `summary.total/count/pending/approved/paid` |
| GET /admin/attendance?date= | **new** `GET /api/mech/admin/attendance` |

## 49. Sign-in success screen

Both login routes now also return:

```json
"employee": { "id": 14, "name": "Arun Kumar", "initials": "AK", "hasPhoto": true,
              "photo_url": "/api/mech/employee/avatar", "job_title": "Service Engineer",
              "company_id": 1, "company_name": "MechSculpt", "city": "Chennai",
              "signedInLabel": "Signed in to MechSculpt · Chennai" }
```

`GET /api/mech/employee/avatar` (Bearer) returns the photo as a 256 px JPG (with `ETag`; send `If-None-Match` to get 304).
It returns 404 when the employee has no photo: show `initials`. `photo_url` is null when there is no photo.

## 50. Home

`GET /api/mech/home` (Bearer)

```json
{ "employee": { "…": "same as section 49" },
  "attendance": { "state": "not_checked_in", "stateLabel": "Not checked in", "date": "2026-11-11",
                  "shift_start": "09:00", "shift_end": "18:00", "shiftStartDisplay": "9:00 AM",
                  "checked_in_at": null, "checked_out_at": null,
                  "late_minutes": 12, "isLate": true, "lateLabel": "Late 12m", "graceMinutes": 5,
                  "work_mode": null, "showViewAttendance": true, "showCheckInAgain": false,
                  "activeRequest": null, "isWorkingDay": true, "onLeave": false, "…": "…" },
  "badges": { "notices_unread": 3, "notices": { "count": 3, "display": "3", "visible": true },
              "notifications_unread": 1, "notifications": { "…": "…" } },
  "isAdmin": false, "serverTime": "2026-11-11T04:12:00Z" }
```

- `state`: `not_checked_in`, `checked_in`, `on_break`, `on_permission` (a pending or approved break / permission request covers this moment while checked in) or `checked_out`.
- `late_minutes` is computed on the server from the working schedule (same rules and grace time as section 22). Before check-in it counts the minutes since the shift start once past the grace time; after check-in it is the first check-in minus the shift start.
- `work_mode` is the check-in type of the current / last session: `office`, `home` or `customer_site`.
- After check-out, `showViewAttendance` is false and `showCheckInAgain` is true.

`GET /api/mech/notices/unread-count` returns `{ "count": 3, "display": "3", "visible": true }` (`display` is `"99+"` above 99; `visible` is false at 0).

## 51. CRM stage tabs

App stage of an RFQ (`app_stage`), computed in Odoo (paseo_ms_target):

| app_stage | Label | Colour | When |
|---|---|---|---|
| `submitted` | Submitted | `#16A34A` | created from the app (or resubmitted / changed after approval), waiting for the RFQ approver |
| `approved` | Approved | `#2563EB` | approved by the RFQ approver (opportunities created in Odoo start here) |
| `rejected` | Rejected | `#DC2626` | sent back by the approver with a reason; the employee fixes it and resubmits |
| `lost` | Lost | `#6B7280` | Odoo lost (archived with a lost reason) |
| `quoted` | Quoted | `#7C3AED` | a quotation was sent to the customer |
| `sale_order` | Sale order | `#EA580C` | a sales order is confirmed |

The most advanced one wins: lost → sale order → quoted → approval state.

**Counts**: `GET /api/mech/crm/opportunities/stage-counts?month=2026-11` →
`{ "submitted": 3, "approved": 2, "rejected": 1, "lost": 1, "quoted": 4, "sale_order": 2, "total": 13,
   "tabs": [ { "key": "submitted", "label": "Submitted", "color": "#16A34A", "count": 3 }, "…" ],
   "header": { "title": "CRM", "employeeName": "Arun Kumar" }, "month": "2026-11", "monthLabel": "November 2026",
   "previousMonth": "2026-10", "nextMonth": "2026-12" }`

**List of one tab**: `GET /api/mech/crm/opportunities?stage=submitted&month=2026-11&q=&page=1`.
The counts accept the same filters as the list (`month`, `q`, `mine`, `company_id`, `stage_id`, `status`), so the tab numbers always match the rows.
`month` filters on the creation date in the employee's time zone. Without `month`, all months are counted.

Every list row (and the details) now also has: `id`, `number`, `title`, `created_on` (YYYY-MM-DD), `app_stage`, `app_stage_label`, `app_stage_color`, `extension_status`.
`stage` stays the Odoo pipeline stage `{id, name}` for older app builds.

> **Changed – which RFQs an employee sees:** only the employee's own RFQs (submitted by the employee from the app, or with the employee as salesperson).
> To go back to the old rule (all opportunities of the employee's company), set the system parameter `jwt_provider2.crm_visibility` = `company`.

## 52. RFQ details – Rejected / Lost

`GET /api/mech/crm/opportunity/{id}` now also returns:

```json
{ "editable": false, "canEdit": false, "canResubmit": true,
  "locked_reason": null,
  "approval": { "state": "rejected", "approver": { "id": 9, "name": "Priya Shankar", "team": "Sales" },
                "approved_by": null, "approved_on": null, "submitted_on": "2026-11-02", "resubmit_count": 0 },
  "rejection": { "by_name": "Priya Shankar", "by_team": "Sales", "on": "2026-11-10", "at": "2026-11-10T06:20:00Z",
                 "reason": "Drawing and cylinder size missing. Add them and send it again.",
                 "label": "Rejected by Priya Shankar (Sales) · 10 Nov 2026" },
  "lost": null,
  "extension": { "status": null, "requested_deadline": null, "current_deadline": "2026-11-09",
                 "reason": null, "requested_on": null, "decided_on": null, "refuse_reason": null, "can_request": true },
  "attachments": [ { "id": 901, "name": "Drawing.pdf", "mimetype": "application/pdf", "size": 1468006,
                     "url": "/api/mech/crm/opportunity/318/attachment/901",
                     "created_on": "2026-11-02", "createdOnDisplay": "02 Nov 2026", "fileType": "PDF",
                     "sizeDisplay": "1.4 MB", "previewable": true,
                     "meta_url": "/api/mech/attachments/901", "preview_url": "/api/mech/attachments/901/preview",
                     "content_url": "/api/mech/attachments/901/content",
                     "download_url": "/api/mech/attachments/901/content?e=14&exp=1762845600&sig=…&download=1",
                     "download_url_expires_at": "2026-11-11T07:20:00Z" } ] }
```

- `editable` / `canEdit` is false for `lost`, `quoted` and `sale_order`; `locked_reason` then says why.
  Updating a quoted or sale-order RFQ returns 409. (A lost RFQ is renewed with a later `rfq_deadline`, section 17 or 53.)
- `rejection` is set only while the RFQ is rejected. `lost` (`reason`, `on`) only when it is lost.

## 53. Edit, Edit & resubmit, deadline extension, attendance

- **Update** (section 17): when the RFQ was **approved**, any change sends it back to **submitted** for a new approval (`"reapproval": true`). `PUT` is accepted too. Sending `"resubmit": true` on a rejected RFQ is the same as the resubmit route.
- **Resubmit**: `POST /api/mech/crm/opportunity/{id}/resubmit` with the edited fields (optional, same rules as update). Only for rejected RFQs (409 otherwise). The RFQ moves to **submitted**, the rejection is cleared (kept in the chatter) and the approver gets a to-do. A deadline already passed is moved to today + the RFQ deadline days, so the daily job does not mark it lost right away.
- **Deadline extension** (no approval since 20.0.1.9.0): `POST /api/mech/crm/opportunity/{id}/deadline-extension` with `{ "new_deadline": "2026-12-15", "reason": "Customer asked for two more weeks" }`.
  `new_deadline` must be after the current deadline and not in the past; `reason` is required (max 500). The deadline is applied at once. A **lost** RFQ is renewed: CRM stage **New**, approval **submitted** (`"revived": true`). The same happens when `rfq_deadline` is changed with the update route. `extension_status` / `extension.status` are now always `null`. 409 when the sale order is confirmed.
- **Attendance** `POST /api/mech/attendance` (JSON-RPC): send `Authorization: Bearer <accessToken>`; the employee comes from the token only (email or PIN login). `emp_pin` is not accepted; without a valid token the result is `statusCode` 401.

## 54. Attachment preview

- `GET /api/mech/attachments/{id}` → `name`, `mimetype`, `size`, `sizeDisplay`, `created_on`, `page_count` (PDF), `preview_url`, `download_url`, `fileType`, `previewable`.
- `GET /api/mech/attachments/{id}/preview` (Bearer) → an image: photos resized to max 1080 px, a PDF page as JPG (`?page=2` for the next pages). 415 JSON when no preview can be made (e.g. DWG, or no PDF renderer on the server: install PyMuPDF or poppler-utils).
- `GET /api/mech/attachments/{id}/content` → the original file. Works with the Bearer header, or with the signed `download_url` (valid 15 minutes, no header needed, so "Open in another app" can use it). `?download=1` for a download.
- Only files of the employee's own RFQs, leave requests and expenses are served (404 otherwise).

## 55. Devices and notifications

- `POST /api/mech/devices` `{ "push_token": "…", "platform": "android", "lang": "ta_IN", "app_version": "1.2.0" }` – call at app start and after sign-in. `POST /api/mech/devices/unregister` `{ "push_token": "…" }`, or send `push_token` to the logout route.
- `GET /api/mech/notifications?page=1&limit=20` (`&unread=true`) → rows `id`, `type`, `title`, `body`, `created_at`, `read`, `deep_link`, `data`, plus `unreadCount`.
- `POST /api/mech/notifications/{id}/read`, `POST /api/mech/notifications/read-all`.
- **Push `rfq_rejected`** (when the approver rejects): data `{ "type": "rfq_rejected", "rfq_id": "318", "rfq_number": "RFQ-HM-26-0919", "reason": "Drawing missing", "deep_link": "app://crm/rfq/318", "notification_id": "77" }`, title "RFQ rejected", body "RFQ-HM-26-0919 was rejected: Drawing missing. Tap to fix and resubmit.".
  Also sent: `rfq_approved`, `rfq_lost`, `rfq_extension_approved`, `rfq_extension_refused`. Texts follow the app language (English, Tamil, Hindi).
- Push needs the Firebase service-account JSON in **Settings › General Settings › Mobile App › Push Notifications**. Without it, notifications are still listed in the app. HR sees them under **Employees › Configuration › Mobile App Notifications** (with the push status).

## 56. Approvers, expenses, admin

- Overtime (`summary`, `requests/{id}`, `request`): `approver` is now the employee's **reporting manager**: `{ "id": <employee id>, "employeeId", "name", "role": "Reporting manager", "jobTitle", "otApprover": { "id": <user id>, "name" } }`. Without a manager, the company's monthly OT approver with role "Overtime approver". The OT list is still approved in Odoo by the monthly OT approver (`otApprover`).
- Expenses (`GET /api/mech/expenses`, see section 57): `approver { "id", "name", "team", "role" }` (the employee's Expense approver and that person's department, e.g. "Accounts"), `period.label` ("This month"), and `summary.total`, `count`, `pending`, `approved`, `paid`.
- Language (`PUT /api/mech/employee/language` `{ "lang": "ta_IN" }`): `en_US`, `ta_IN` or `hi_IN` (Odoo does not need these languages installed). `GET /api/mech/employee/preferences` lists them in `languages` with `nativeName`.
- Account deletion: the response has `requestRef` (`HR-0021`), `slaWorkingDays: 7` and `expectedBy`. Every request item has `requestRef`.
- App version: `currentVersion`, `latestVersion`, `minRequired { build, version }` and `releaseNotes` (list of lines of every newer release).
- **Admin › Team attendance**: `GET /api/mech/admin/attendance?date=2026-11-11&status=late&q=&page=1&limit=20`. `date` defaults to today in the company time zone. Returns `summary` (`employees`, `present`, `late`, `absent`, `notCheckedIn`, `onLeave`, `statusCounts`) and one row per employee (status, colours, first check-in, last check-out, late minutes, worked hours). 403 "Only admins can see this page." unless the employee is marked **App Admin** (Employee › Mobile App tab) or their user is an Attendance Officer / Administrator or HR Administrator.

## 57. Expenses – Bearer token (changed in 20.0.1.8.0)

The three expense routes now work like the other mobile APIs: `Authorization: Bearer <accessToken>` header,
plain JSON body (no JSON-RPC envelope), and the answer `{ "success", "statusCode", "data" }` with the same HTTP status.
`emp_pin` and `log_company_id` are no longer used: the employee and company come from the token.
A body still wrapped as `{"jsonrpc": "2.0", "params": {...}}` is accepted, but the token is required.

| Route | Method | Parameters |
|---|---|---|
| `/api/mech/expenses` | GET (or POST) | `year`, `month` (default this month) or `date_from` + `date_to` (YYYY-MM-DD); `limit` (default 80, max 500), `offset` |
| `/api/mech/expense/categories` | GET (or POST) | – |
| `/api/mech/expense/create` | POST | see below |

```
GET /api/mech/expenses?year=2026&month=12&limit=20&offset=0
Authorization: Bearer <accessToken>
```

```
POST /api/mech/expense/create
Authorization: Bearer <accessToken>
Content-Type: application/json

{
  "category_id": 2,
  "amount": 450,
  "date": "2026-12-09",
  "description": "Taxi to site",
  "job_id": "JOB-0042",
  "receipt_name": "taxi.jpg",
  "receipt_data": "<base64>",
  "submit": true
}
```

- `category_id` and `amount` are required. `date` defaults to today, `description` to the category name.
- `job_id`: the job order name, or its id.
- Receipt optional: `.pdf`, `.jpg`, `.jpeg` or `.png`, max 5 MB. It can then be opened with `GET /api/mech/attachments/{id}/content`.
- `submit` (default true) sends the claim for approval; `false` only saves it.
- Errors: 401 no / invalid token, 400 missing or invalid fields, 404 category or job order not found.


---

# New in 20.0.1.15.0

## 58. Attendance / overtime report by e-mail (Bearer token)

`POST /api/mech/reports/attendance/email` and `POST /api/mech/reports/overtime/email`

Same parameters as the download routes (`GET /api/mech/reports/attendance|overtime`), in the JSON body (or the query string). All optional:

```json
{ "date_from": "2026-11-01", "date_to": "2026-12-18", "format": "xlsx", "layout": "day", "scope": "self", "send_to": "work" }
```

- `date_from`, `date_to`: `YYYY-MM-DD`, at most one year. Both left out = this month up to today.
- `format`: `pdf` (default) or `xlsx`. `layout`: `day` (default) or `month`. `scope`: `self` (default) or `team` (app admins only).
- `send_to`: `work` (default) or `private`. The mail goes only to the address saved on the employee's profile, never to one typed in the app.

```json
{ "success": true, "statusCode": 200, "data": {
    "message": "Your attendance report has been sent to a***@mechsculpt.com",
    "sentTo": "a***@mechsculpt.com", "kind": "attendance", "format": "xlsx",
    "dateFrom": "2026-11-01", "dateTo": "2026-12-18", "layout": "day", "scope": "self" } }
```

| Status | When |
|---|---|
| 400 | No e-mail address on the profile, bad `format` / `layout` / `scope`, dates missing, wrong or more than a year apart |
| 403 | `scope=team` and the employee is not an app admin |
| 429 | More than 10 e-mails in an hour (shared with the payslip and statement e-mails) |

The report is attached as PDF or Excel and sent within a minute by the mail queue.

## 59. Shift reminders (push, no API call)

A scheduled action ("Mobile App: check-in / check-out reminders") runs every minute and pushes, to every phone registered with `POST /api/mech/devices`:

- **5 minutes before the shift starts** – `type: "checkin_reminder"`, title "Check-in reminder", body "Your shift starts at 9:00 AM. Don't forget to check in."
- **5 minutes before the shift ends** – `type: "checkout_reminder"`, title "Check-out reminder", body "Your shift ends at 6:00 PM. Don't forget to check out."

Since 20.0.1.30.0 the same notification is sent again **at the shift start time** (still not checked in) and **at the shift end time** (still checked in), up to 15 minutes late.

Push data: `{ "type": "checkin_reminder", "time": "9:00 AM", "date": "2026-12-19", "deep_link": "app://attendance", "notification_id": "81" }`. Each reminder is also listed in `GET /api/mech/notifications`.

Rules:
- The time comes from the employee's working schedule of the day (first period start, last period end), in the employee's time zone. Texts follow the app language (English, Tamil, Hindi).
- Before and at the time: each once per employee and day.
- No check-in reminder if the employee already checked in today; no check-out reminder unless the employee is checked in.
- Nothing on a week off, public holiday or day with leave, or for a flexible schedule.
- Nothing for employees who switched notifications off in the app or have no registered phone.
- System parameters: `mech.reminders_enabled` (True / False) and `mech.reminder_lead_minutes` (default 5).


---

# New in 20.0.1.16.0

## 60. Notification sound (push, no API call)

Every push Odoo sends has a notification part (title and body), so every push now carries the three fields the app needs to play its own sound instead of the phone's default:

| FCM field | Value |
|---|---|
| `android.notification.channel_id` | `general_v2` (the old channel `general` is retired and never sent) |
| `android.notification.sound` | `mech_chime` |
| `apns.payload.aps.sound` | `mech_chime.caf` |

`android.priority` is `HIGH`. All `data` values are strings. Data-only pushes are not sent by Odoo, so none needs a sound. Older app builds ignore the new fields and play the default sound.

**Sound and channel per notification type.** On Android 8+ the channel decides the sound, so each sound has its own channel (the app must create them). Switch: `mech.push_sound_per_type` (default True; False = chime on `general_v2` for every push). The split is in `models/push_sound.py` (`TYPE_SOUND`):

| Sound | Android channel (system parameter) | Android sound | iPhone sound | Types |
|---|---|---|---|---|
| chime | `general_v2` (`mech.push_channel_id`) | `mech_chime` | `mech_chime.caf` | everything else, test push |
| alert | `alert_v2` (`mech.push_channel_alert`) | `mech_alert` | `mech_alert.caf` | `rfq_rejected`, `checkin_reminder`, `checkout_reminder` |
| success | `success_v2` (`mech.push_channel_success`) | `mech_success` | `mech_success.caf` | `rfq_approved`, `rfq_extension_approved`, `overtime_approved`, `leave_approved` |
| pop | `pop_v2` (`mech.push_channel_pop`) | `mech_pop` | `mech_pop.caf` | `rfq_lost`, `rfq_extension_refused`, `overtime_rejected`, `leave_rejected` |

The channel ids `alert_v2`, `success_v2` and `pop_v2` are my proposal following `general_v2`: they must match what the app team creates (change them in the system parameters if different). A phone whose app lacks a channel plays the app's default channel.

Settings > Mobile App > Test connection now also lets FCM validate these fields.


---

# New in 20.0.1.17.0

## 61. Send app login details (Odoo button, no API call)

Employee form, button **Send App Login Details** in the header (HR users only, saved active employee). Nothing is generated or changed: the e-mail carries the employee's existing PIN and existing mobile app password. The button opens a confirm window (employee, work e-mail, PIN) and the password is read from the employee record, nobody types it. Since 20.0.1.18.0 a readable copy of the app password is kept in the hidden field `mobile_password_plain` (HR users only), filled whenever Change Password is used and cleared on account deletion. Employees whose password was set before this version have only a hash: HR sets it once with Change Password, then sends. The employee stays signed in. Needs a PIN, a saved app password, a work e-mail on the employee and an e-mail address on the company.

E-mail template "Mobile App: login details" (Settings > Technical > Email Templates, kept on upgrades):
- From: the company e-mail. To: the employee's work e-mail. Cc: system parameter `mech.hr_contact_email` (also shown as "Contact HR" in the footer).
- Option A: employee's company name and the attendance PIN. Option B: work e-mail and the mobile app password.
- App Store / Google Play buttons use the Store URL of the newest published release per platform in Mobile App Versions (highest version, then build number). A platform without a published release that has a Store URL shows no button.
- The sent mail is deleted, but the Cc copy stays in the HR mailbox and contains the password.

---

## 54. Check-in / check-out coordinates and menu privileges (20.0.1.22.0)

### `job_id` on `POST /api/mech/attendance` (changed in 20.0.1.23.0)

`job_id` is now the **database id** of the job order, as a JSON integer (the `id` from the job list, section 8). The job name is no longer accepted.

```json
{ "jsonrpc": "2.0", "params": { "type": "check_in", "check_in_type": "customer_site", "job_id": 12 } }
```

- Optional. Leave it out (or send `null`, `false` or `0`) when there is no job.
- On check-in it is saved on the new attendance. On check-out it replaces the job of the open attendance; without it, the check-in job is kept.
- A string (`"12"`, `"JO-0012"`), decimal or negative value gives `400`. An unknown id, or a job of another company, gives `404`. Nothing is saved in either case.

### Latitude / longitude on `POST /api/mech/attendance`

Send `latitude` and `longitude` (numbers or numeric strings; `lat` / `lng` / `long` also accepted) in the JSON body of a check-in **or** check-out.

| Type | Stored in (standard Odoo fields) |
|---|---|
| `check_in` | `in_latitude`, `in_longitude` |
| `check_out` | `out_latitude`, `out_longitude` |

- Both are optional, but must be sent together. Only one of them, a non-number, a latitude outside -90..90 or a longitude outside -180..180 gives `400` and nothing is saved.
- The success response now has `latitude` and `longitude` (the values saved, `null` when none were sent).

### `GET /api/mech/menu-privileges`

`Authorization: Bearer <employee accessToken>`. The employee comes from the token only.

```json
{ "success": true, "statusCode": 200,
  "data": { "message": "Menu privileges fetched successfully",
            "crm": true, "leave": false, "expense": false, "overtime": false,
            "payslip": false, "my_attendances": true, "notices": true } }
```

Set per employee on Employee › Mobile App › Menu Privileges. `my_attendances` and `notices` are on by default; `crm` follows the employee's `is_salesperson` (and can be changed by hand); `leave`, `expense`, `overtime` and `payslip` are off until HR switches them on. Missing / invalid token: `401`.

---

# Changes in 20.0.1.24.0

All routes use `Authorization: Bearer <accessToken>`; the employee comes from the token only.
Another employee's or company's record answers `404`. Times are UTC ISO 8601.

## A. Payslip download with an e-mailed code

| Route | Body | Success `data` |
|---|---|---|
| `POST /api/mech/payslips/<id>/download-code` | – | `sentTo` (masked), `expiresIn` 300, `resendIn` 30, `attemptsLeft` |
| `POST /api/mech/payslips/<id>/download-code/verify` | `{"code": "482913"}` | `downloadUrl`, `expiresAt` |
| `GET <downloadUrl>` | – | The PDF. Works once, for 1 minute. Send the Bearer token too |

| Status | `data.code` | When |
|---|---|---|
| 400 | `invalid_code` (+`attemptsLeft`) | Wrong code |
| 400 | – | No work e-mail on the profile |
| 410 | `code_expired` | Older than 5 minutes, already used or replaced; also a used or old link |
| 423 | `code_locked` (+`lockedUntil`) | 3rd wrong code. Both routes, for 15 minutes |
| 429 | – | Resend within 30 seconds |
| 503 | – | The e-mail or the PDF could not be produced |

**Switch** (Settings, "Payslips & Expenses", off after upgrade). When on: the payslip list has no
`netPay`, `grossPay` or `downloadUrl`, and the old direct download answers `403`.
When off: both work as before. `.../email` is unchanged and works during a lock.

## B. Expenses

* `GET /api/mech/companies` and `/companies/search`: each company adds `city` and `currency {code, symbol}`.
* `GET /api/mech/employees?q=&page=&limit=30`: active employees of your company; `id, name, code, job_title`.
  Add `purchase_person=1` to list only employees ticked as **Purchase Person**.
* `GET /api/mech/vendors?company_id=&q=&page=&limit=`: `id, name, city, phone, gstin, email`.
* `POST /api/mech/vendors` `{company_id, name, phone, gstin?, email?}` -> `{vendor, existing}`.
  Same phone (ignoring spaces and country code) or GSTIN returns the existing vendor. Bad GSTIN: `400`.
* `GET /api/mech/expense/categories?company_id=`.
* `POST /api/mech/expense/create` adds `company_id`, `purchase_person_id`, `vendor_id`, `invoice_number`
  (up to 64), `allow_duplicate_invoice`. Category, vendor and job must belong to the company (`404`).
  Same vendor and invoice number on a claim that was not refused: `409` `duplicate_invoice`, nothing saved.
* `GET /api/mech/expenses`: claims for all companies. Summary totals are in your own company's currency.

The claim object adds `claim_number`, `company {id, name, currency}`, `purchase_person {id, name, code}`,
`vendor {id, name, city, phone}`, `invoice_number`, `submitted_by {id, name}`,
`receipts [{id, name, size}]` and `decision {by_name, on, reason}` (null while pending).

| Route | Rules |
|---|---|
| `GET /api/mech/expenses/<id>` | `{expense}` |
| `POST .../<id>/update` | Pending only (`409` if decided). Send only changed fields; `null` clears. `remove_receipt`, or a new `receipt_name` + `receipt_data` |
| `POST .../<id>/resubmit` | Refused only. Saves the changes and sends it again |
| `POST .../<id>/withdraw` | Pending only. `{"message": "Claim withdrawn"}` |

## C. Signed-in devices

Send these headers at login: `X-Device-Name`, `X-Device-Platform` (`ios`, `android`, `web`),
`X-Device-OS`, `X-App-Version`.

| Route | Answer |
|---|---|
| `GET /api/mech/employee/sessions` | `{sessions: [{id, device, platform, city, lastActiveAt, isCurrent}], count}` |
| `POST /api/mech/employee/sessions/<id>/revoke` | `Device signed out`; `400` for the current one, `404` unknown |
| `POST /api/mech/employee/logout-all` | `Signed out of all devices` (every session and push token) |

A session ended by someone else (other device, sign out of all, PIN change, HR) answers `401` with
`data.code` = `session_revoked`. JSON-RPC attendance routes put this inside `result`.
An expired token answers `401` without a code. `city` needs a GeoIP database on the server.

## D. Overtime

* `POST /api/mech/overtime/requests/<id>/update` `{date, start_time, end_time, site, reason, job_id, resubmit}`:
  send only what changes. Answers `{message, request, approver}`. `409` when approved, rejected without
  `resubmit`, or the month is closed.
* `POST /api/mech/overtime/request` accepts `employee_id` from app admins only (`403` otherwise).
  For another employee of the admin's company it is approved at once.
* The request object adds `decision {byName, on, note}` (null until decided).

---

## Added in 20.0.1.29.0

All but the companies list need `Authorization: Bearer <accessToken>`.

### Contact persons of a customer
`GET /api/mech/partners/<partner_id>/contacts?page=1&limit=20&q=&company_id=`

`POST /api/mech/partners/<partner_id>/contacts`
```json
{ "name": "Vignesh R", "phone": "98400 12345", "email": "v@example.com", "function": "Engineer" }
```
`name` and a phone or e-mail are required. 409 (with the existing contact) when the customer
already has a contact of that name.

CRM create / update: send `partner_id` (customer) and `contact_id` (contact person).

### Expense paid by
`GET /api/mech/expense/payment-methods?company_id=`

Expense create / update / resubmit also take `payment_mode` (`own_account`, default, or
`company_account`) and `payment_method_line_id` (company-paid; default: the first method).

### Companies
`GET /api/mech/companies` now returns `code` for each company (null when not set).

## Approvals (20.0.1.31.0)

Header on every call: `Authorization: Bearer <employee accessToken>`.

**Setup (HR):** employee form > Mobile App tab > Menu Privileges > tick **Approvals**, then choose the modules.
The employee needs a Related User, and that user must be the approver in Odoo:

| module | what is listed | approver |
|---|---|---|
| crm | RFQs submitted for approval | Company > RFQ Approver |
| overtime | submitted overtime requests | Company > OT Approver |
| leave | time off waiting for (first or second) approval | Odoo's responsible: Time Off approver / manager / HR Responsible |
| expense | submitted expense claims | Approver (manager) on the expense |

`GET /api/mech/menu-privileges` now also returns `"approvals": true, "approval_modules": ["crm","overtime","leave","expense"]`.
`GET /api/mech/home` now also returns `badges.approvals` = `{"count": 3, "display": "3", "visible": true}`.

### GET /api/mech/approvals/summary
```json
{"total": 3, "modules": [{"module": "crm", "name": "CRM", "pendingCount": 2},
                          {"module": "leave", "name": "Leave", "pendingCount": 1}]}
```

### GET /api/mech/approvals/{module}?page=1&limit=20
```json
{"module": "overtime",
 "items": [{"id": 1, "module": "overtime", "reference": "OT/2027/00001", "title": "Staff Emp",
            "subtitle": "Rig 1", "requestedBy": {"id": 5, "name": "Staff Emp", "jobTitle": null, "department": null},
            "requestedOn": "2027-01-02T09:06:24Z", "date": "2027-01-01",
            "amount": null, "hours": 2.0, "status": "pending", "statusLabel": "Pending",
            "company": {"id": 1, "name": "My Company"}}],
 "pagination": {"page": 1, "limit": 20, "total": 1, "totalPages": 1, "hasNext": false, "hasPrevious": false}}
```
`amount` (crm, expense) is `{"amount": 100.0, "currency": "INR", "currencySymbol": "₹"}`.

### GET /api/mech/approvals/{module}/{id}
`item` = the list fields plus `details` and `attachments` `[{id, name, mimetype, size, url}]`.

| module | details |
|---|---|
| crm | customer, customerName, contactName, phone, email, deadline, salesperson, remarks, resubmitCount |
| overtime | start, end, hours, approvedHours, dayType, site, reason, job, task |
| leave | leaveType, dateFrom, dateTo, numberOfDays, numberOfHours, duration, reason, validationType, firstApprovedBy |
| expense | category, expenseDate, amount, paidBy, paymentMethod, purchasePerson, vendor, invoiceNumber, job, notes |

### GET /api/mech/approvals/{module}/{id}/attachments/{attachmentId}
Downloads the file (same Authorization header).

### POST /api/mech/approvals/{module}/{id}/approve
Body `{}`. Optional: overtime `{"approved_hours": 1.5}`, expense `{"confirm_duplicate": true}`.
```json
{"message": "Request approved", "id": 1, "module": "overtime", "status": "approved", "pendingCount": 0}
```
Two-step leave returns `"status": "second_approval"` after the first approval.

### POST /api/mech/approvals/{module}/{id}/reject
Body `{"reason": "Not planned"}` (required). Returns `"status": "rejected"`.

| code | meaning |
|---|---|
| 400 | reason missing, bad value, or Odoo refused the action (message says why) |
| 403 | Approvals / module not enabled, no Related User, or the user has no Odoo rights |
| 404 | request not found or not assigned to this approver |
| 409 | already decided; or `"duplicate": true` for an expense (send `confirm_duplicate`) |

## 20.0.1.32.0

### CRM approval filters
`GET /api/mech/approvals/crm?state=&date_from=&date_to=&month=&salesperson_id=&page=&limit=`

| parameter | meaning |
|---|---|
| state | `submitted` (default), `approved` or `rejected` |
| date_from, date_to | YYYY-MM-DD, both included; the day the RFQ was submitted |
| month | YYYY-MM, instead of the two dates |
| salesperson_id | one id, or several separated by commas |

The response also has `state` and `stateCounts` (`{"submitted": 2, "approved": 1, "rejected": 0}`, with the same
date and salesperson filter). Items have `status` pending / approved / rejected and `salesperson`.
Approved and rejected RFQs can be opened (detail, files) but not decided again.

`GET /api/mech/approvals/crm/salespersons` : employees ticked **Is Salesperson** in the approver's companies.
`{"salespersons": [{"id": 5, "name": "Ravi Kumar", "jobTitle": null, "company": {"id": 1, "name": "..."}}], "count": 1}`

### GST / Non GST
- `POST /api/mech/expense/create` and `/api/mech/expenses/{id}/update` accept `gst_status` = `GST` or `NONGST`.
  The chosen vendor must have the same GST-Status, else 400 "<vendor> is not a GST vendor". Claims return `gst_status`.
  Without `gst_status` the claim takes it from the vendor (Odoo default: Non-GST). The field is
  `hr.expense.gst_status` of paseo_ms_expense (stored as gst / non_gst).
- `GET /api/mech/vendors?gst_status=GST|NONGST` lists only that kind. Vendors return `gst_status`.
- `POST /api/mech/vendors` accepts `gst_status` (with a GSTIN and no value it is GST). An existing vendor of the
  other kind answers 409.

### Profile
`GET /api/mech/employee/profile` returns `employee.blood_group` and `header.bloodGroup` (`"O+"` or null).

### Company - Country
Companies list / search return `country` and `displayName`. Login returns `company_display_name`,
and `employee.signedInLabel` is now `"Signed in to <Company> - <Country>"`.

### Default job number
- `GET /api/mech/work-locations` returns `default_job_number` `{id, name}` or null for each location.
- `GET /api/mech/jobs` (and `/jobs/search`) accept `work_location_id` or `location_type`
  (`onsite`, `home`, `office`, `other`): only the job numbers of that location, the default first with
  `isDefault: true`; the response has `default_job_number`.

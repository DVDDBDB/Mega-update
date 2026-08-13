# Megatronix Vision — ERP & CRM

Simple business management tool for Megatronix Vision (Robusto Cases, drones, accessories).
Real backend: FastAPI + MongoDB + JWT + bcrypt. Frontend: React, Tailwind, shadcn/ui.

## Design system
- Warm neutral canvas (cream) + burnt amber primary `24 88% 42%`, graphite sidebar rail.
- Fonts: Space Grotesk (display/numbers) + Manrope (body). All colors are HSL tokens in `index.css`.
- Light default, dark + system themes from My Profile.

## Implemented
1. Auth: signup + email verification code, login (remember me), forgot/reset password, logout, session mgmt, account activation/deactivation. Default avatar with initials keyed on user email.
2. Roles: admin, sales, telecaller, staff + custom roles. Per-module x per-action permission matrix (view/add/edit/delete/export/email/approve/assign/reassign), enforced server-side at the query level.
3. Staff Management: create logins, credentials email, reset password, activate/deactivate, revoke, per-user permission overrides, last login / created date.
4. CRM: leads with full field set, lead numbering, assignment + reassignment history, statuses, search/filters/export, lead detail sheet with Overview / Follow-ups / Timeline / Documents.
5. Follow-ups: today / overdue / upcoming / completed buckets, log + auto-schedule next follow-up, lead status transition.
6. Customers: leads auto-move here when an invoice is created (no duplicates, history preserved).
7. Documents: Quotations -> Proforma Invoices -> Invoices conversion, Purchase Orders, product presets, discount row hidden when zero, printable/PDF view, template-driven email with default CC rules, payments + payment history.
8. Inventory: stock table, low-stock alerts, stock in/out with full movement history, barcode/SKU lookup.
9. Admin Settings: company, bank, product presets + categories, suppliers, markup rule, tax rates, T&C per document, SMTP + CC rules, email templates with variables, document numbering, roles & permissions, activity log/audit trail, email outbox.
10. Analytics (admin only): funnel, conversion rates, monthly trends, source & product performance, employee performance table, date/employee/source filters.
11. Notifications, global search, CSV export, responsive mobile layout.

## Team productivity additions (v2)
12. **Command palette (Ctrl/Cmd + K)** — search any record and jump to any page or quick action
    (new lead / quotation / invoice / PO, today's & overdue follow-ups) without touching the mouse.
13. **Pipeline Kanban board** — third tab in CRM. Drag a lead card into another column to change its
    stage; columns show lead count and total value. Read-only for roles without edit rights.
14. **Bulk actions on leads** — multi-select rows, then bulk change status, bulk reassign (admin only)
    or export just the selection. Assignment history and audit log are written for every lead touched.
15. **CSV lead import** — upload or paste a CSV (IndiaMART / exhibition lists), preview the parsed rows,
    optionally assign all of them to one salesperson, and skip rows whose phone number already exists.
16. **Duplicate enquiry detection** — while typing a phone or email in the New Lead form, the app warns
    if the same enquiry already exists and shows who is handling it. Phone matching ignores spaces,
    dashes and country code.
17. **WhatsApp quick message** — one tap from a lead opens WhatsApp with a pre-written opening line
    containing the customer name, staff name and interested product.
18. **Receivables page** — outstanding money bucketed by ageing (not due / 1-30 / 31-60 / 61-90 / 90+),
    total and overdue summary cards, and a one-click payment reminder that uses the saved
    payment-reminder template with the correct CC list.
19. **Reorder suggestions** — Inventory → Reorder lists every product at or below its minimum level with
    a suggested order quantity, preferred supplier and estimated cost. Tick items and the app starts a
    purchase order with supplier, products, cost and tax already filled in.
20. **"Going quiet" widget** on the dashboard — leads with no scheduled follow-up and no activity for a
    week, with an idle-day counter, so nothing dies silently.

## Operations upgrade (v3 — June 2026)
21. **Invoice OCR on Receive goods** — upload a photo or PDF of the supplier bill and a vision model
    (`gemini-3-flash-preview` via the Emergent LLM key, `POST /api/inventory/ocr-invoice`) reads the
    supplier, GSTIN, invoice number and date, every product line with qty/rate/GST, freight and other
    charges and the bill total. Lines are fuzzy-matched to the catalogue (auto-match at 0.82, "looks
    close" warning between 0.6 and 0.82) and to the selected purchase order, new items are flagged, and
    warnings are raised when the read lines or the PO total do not agree with the printed bill total.
    Every field stays editable, and each receipt is stored in `goods_receipts`.
22. **Auto stock-out on tax invoices** — creating an invoice (directly or by converting a proforma)
    issues stock for every line and writes a Stock Out movement that references the invoice number.
23. **Unknown products go negative** — a product on an invoice that is not in the catalogue is created
    automatically, goes to negative stock, is shown in red with a "Negative" badge and a banner in
    Inventory, and all admins plus the staff member who raised the invoice are notified in-app.
24. **PO matching in Add stock** — the manual add-stock dialog can book the quantity against an open
    purchase order (only POs that actually have that product pending) with a "Mark fully received" option.
25. **Converted leads leave the CRM** — moving a lead to Converted hides it from the Leads list and the
    Pipeline, closes every open follow-up automatically, and keeps the record only under Customers.
    `GET /api/leads?include_converted=true` still returns them for reporting.
26. **Stock audit module** — `/api/stock-audits`. Count by scanning barcodes (camera or USB/bluetooth
    scanner; every scan adds one piece, unreadable codes are kept in an unmatched list) or by searching
    and adding products manually. The whole batch is submitted at once, compared line by line with book
    stock, and an Admin approves (stock is corrected with audit-referenced movements) or rejects with
    remarks. Admins are notified on submission, the submitter on the decision.
27. **Accountant role + `stock_audit` permission module** — stock audits are limited to Admin and
    Accountant; approval and rejection remain Admin-only.
28. **Barcode sticker sheets** — "Print stickers" and "Download stickers" on Inventory and on
    Admin Settings -> Products produce an A4 grid of stickers for every (filtered) product with the
    company name, product name, price, barcode and the **model number printed below the barcode**.
    Products now carry an optional Model number field that falls back to the SKU.

## Mobile (v4 — June 2026)
29. **Installable PWA** — `public/manifest.json` (standalone, start_url `/app/dashboard`, amber shield
    icon set incl. maskable), `public/sw.js` (offline navigation fallback + asset cache, never caches
    `/api`), `public/offline.html`, registration in `src/index.js`, `src/lib/pwa.js` (`useInstallPrompt`)
    and a dismissible install banner (`components/common/InstallPrompt.jsx`) plus an install card on
    My Profile. Verified: service worker active and controlling, offline screen renders, manifest and all
    icons served. Android/desktop Chrome shows "Install app"; iOS uses Share -> Add to Home Screen.
    An APK can be generated for free from the deployed URL with pwabuilder.com if a store build is needed.

## Demos, trainings and CRM activity (v5 — June 2026)
30. **CRM follow-up simplified** — the "Follow-up status" dropdown is gone; a logged follow-up is
    always "Completed" and the backend (`create_followup`) now books the next scheduled follow-up
    itself when a next date is given.
31. **Record activity** — a button on every lead row (`RecordActivityDialog`) captures what happened,
    the next activity and the follow-up date without opening the lead.
32. **Add customer directly** — `POST /api/customers` + `CustomerForm`, creating a customer with a
    customer number that never appears in the leads list.
33. **Demos & Training module** — `/api/demos`. Book against a **customer or a CRM lead**
    (`GET /api/demos/contacts` lists both, grouped). Flow: Proposed → Confirmed → Rescheduled →
    Completed → Feedback Received / Cancelled. Emails: proposed dates on creation, confirmation on
    confirm, reschedule notice to the customer **cc the directors** (Admin Settings → Email →
    Directors notify list), and a one-tap rating link on completion. Emails queue in the in-app
    Outbox until SMTP credentials are filled in.
34. **Completion capture** — attendees, actual days, **confirmed travel dates**, products actually
    demonstrated, summary, performance and next outcome. Completing a visit stamps the CRM record:
    a completed follow-up plus `lead.last_demo_note` ("Demo completed on <date> (DEMO-xxxx)…"),
    shown as a green panel on the lead. Outcome "Converted" also converts the lead.
35. **Public feedback** — `/feedback/:token` (no login) with star ratings and comments;
    `GET/POST /api/public/demo-feedback/{token}`, one submission per link, admins notified.
36. **Visit expenses** — categories (train/flight/taxi/hotel/food/local/material/other), bill photo or
    PDF, **bill scanning** (`read_expense_bill`) that auto-fills vendor/date/amount/reference,
    Admin approve/reject with remarks, and bill images auto-deleted after **60 days** via a MongoDB
    TTL index on `demo_bills.expires_at` (amounts are kept for ever).
37. **Expense report** — `GET /api/demos/expenses/summary?period=month|year|all|custom` with
    **Demos and Trainings as separate columns**, plus breakdowns by category, team member and
    customer, claimed vs approved vs pending, an all-bills list and CSV export.
38. **Admin override** — `PATCH /api/demos/{id}/admin` lets an administrator correct every field of any
    record, even a closed one, including status and attendees; each change is written to the timeline
    with the reason and the team is notified. No customer email is sent.
39. **Team productivity** — `GET /api/demos/analytics/team` and a card on Analytics: sessions,
    delivered, field days, average customer rating, conversions, cancellations, spend and cost per
    session per team member.
40. **Accountant role** sees demos and all expenses; **Telecaller** is fully read-only (no schedule,
    confirm, complete, expense or admin controls).

## Verification & polish (v5.1 — June 2026)
41. Full regression pass on the Demos & Training module: backend suite `/app/backend/tests/backend_test.py`
    passed 12/12 across Admin, Sales, Telecaller and Accountant (combined contacts + cross-owner Sales
    access, Demo/Training filtering, confirm/reschedule/complete, outbox, CRM stamping, expenses and
    decisions, reports, admin timeline, one-time public feedback, analytics, authorization).
    Frontend E2E passed in `test_reports/iteration_4.json` and `iteration_5.json`.
42. Fixed in this pass:
    - Completion "products actually demonstrated" now offers the **whole product catalogue** (plan +
      catalogue union), not just the planned products, and the saved list is now shown on the
      Session tab (`dd-products-demonstrated`).
    - Admin override dialog now edits **every** field: contact phone, planned products, products
      demonstrated and the assigned team, on top of the existing fields.
    - Test IDs: `StatCard` emits `data-testid` for the card and its value, demo KPIs are
      `kpi-upcoming|completed|avg-rating|visit-expenses`, `DataTable` takes a `rowTestId` prop so a
      demo row is a single unique `demo-row-<NUMBER>` (mobile card `-mobile`), every Radix
      `SelectItem` auto-emits `option-<value>`, and the remaining demo form/dialog/expense controls
      are instrumented.
    - Inventory: tab strip no longer clips at 390px (`w-max` inside the scroll wrapper).
    - Documents: explicit **Close** button in the sticky sheet action bar (`doc-close`), reachable
      after scrolling; the sheet/dialog X controls carry `sheet-close` / `dialog-close`.
    - Add stock: the PO picker lists only POs with the selected product still pending, now with a
      product-name fallback for legacy PO lines that carry no `product_id`.

## Calendar and automatic dates (v6 — June 2026)
43. **Calendar tab** on Demos & Training (`DemoCalendar.jsx`, `GET /api/demos/calendar?date_from&date_to`).
    Month grid (Mon–Sun, 6 weeks) with prev / next / today, each entry showing a status dot, the
    customer name and the team member initials, colour-coded by status. **Travel days** are drawn with
    a dashed, faded chip and a "· travel" label so a trip is visible separately from the session days.
    Overlapping bookings for the same person are ringed in amber and listed in a clash banner.
    Clicking an entry opens the record. Visibility follows the list scope (Sales see their own),
    Cancelled sessions are hidden, and the window test is a true interval overlap so a session that
    spans the whole window still appears.
44. **Automatic dates** — in the schedule form and in the Confirm / Reschedule dialogs the duration is
    derived from the start and end date (and typing a duration moves the end date). Travel dates mirror
    the session dates for **On-site** visits only and are cleared for Online / At our office; they stay
    editable, and "Match the visit dates again" restores the mirroring.
45. **Clash warning while scheduling** — `GET /api/demos/clashes` (role scoped) is checked as the dates
    and team change; an amber panel names the conflicting session and the person, and saving is still
    allowed with a warning toast.


## Service, processing and profitability modules (v7 — Aug 2026)
46. **Repair Estimates** (`/app/repairs`, `backend/app/routers/repairs.py`) — one record from enquiry to
    invoice: customer (existing customer or CRM lead) and equipment, model, serial, complaint,
    inspection, parts from the catalogue, labour and other charges, GST, validity, advance, repair
    warranty, expected delivery and terms. Statuses Draft → Sent → Approved / Rejected → Repair in
    Progress → Completed → Invoiced. Professional print view and email (`estimate_html`) with a
    public approve/reject link (`/estimate/:token`); the engineer can also record the decision.
    Every edit after Sent needs a reason and becomes a revision. One click raises a real invoice
    (parts issue stock, labour and other charges are flagged `no_stock`). AI (Gemini) suggests
    likely faults, parts and labour from past repairs of the same model. Printed/emailed fields are
    individually switchable.
47. **Data Processing** (`/app/processing`, `routers/processing.py`) — job per customer/project with
    engineer, service type, images / GB / sq km, complexity, stages Queued → Data received →
    Processing → Internal QC → Rework → Delivered, start/pause/resume/finish timer (auto-stops at
    18:30 IST, resume prompt at next login), manual hour entry, rework rounds, delivery link.
    Benchmarks are learned from delivered jobs (hours per size unit), efficiency = expected/active ×
    rework factor × delay factor. Productivity dashboard by engineer, service type, project and month
    with an AI review and applyable benchmark suggestions.
48. **Profitability** (`/app/profitability`, `routers/profit.py`) — per invoice: net revenue (before
    GST) minus weighted-average landed goods cost (built from real receipts, with each receipt's
    freight spread by value or quantity), freight, customer expenses (manual direct costs plus
    approved demo expenses), employee cost (salary ÷ 26 working days; days spent at a customer are
    charged to them and the rest of the month's salary is split across the invoices that person
    raised) and other direct costs. Full cost trail per figure, admin/accountant corrections with an
    audit history, dashboard by customer, product, employee, salesperson, service project and month,
    and an AI review flagging missing costs, odd expenses, thin margins and doubtful allocations.
    New: Service Engineer role, `monthly_salary` on staff, `direct_expenses`, `profit_overrides`,
    `repair_jobs`, `processing_jobs` collections. Modules `repairs`, `processing`, `profitability`.
    Admin accounts: ai.jaineel@gmail.com, jaineel014@gmail.com, web.raybotix@gmail.com.


## Additional charges on quotations and invoices (v8 — Aug 2026)
49. **Additional charges** section under the line items on quotations, proforma invoices and invoices
    (`ChargesSection.jsx`, `Charge` model in `routers/docs.py`). Nothing shows until "Add charge" is
    used; the picker offers the nine standard names (freight/shipping, drawing/design, packing,
    installation, training/demo, travel/conveyance, handling, insurance, other) **most used first**
    with the last settings remembered (`charge_usage` collection, `GET /api/charge-catalogue`), and
    the name can be typed over. Each charge: fixed amount or % of the item subtotal, taxable flag with
    a GST rate, internal remarks that are never printed, an eye toggle to hide it from the customer
    copy, and "what it costs us" which feeds Profitability.
50. Totals follow **Subtotal → Additional charges → Discount → Tax → Grand total** in the form, the
    document view and the print copy; `compute()` returns `charges_total` and stores it on the document.
51. **AI suggestion** (`POST /api/charge-suggest`, Gemini) reads the line items, the customer's earlier
    documents and your usage counts and proposes up to four charges with a reason — **nothing is added
    until the user taps Add**. Charge values, kinds, tax rates and costs are validated server side.
52. **Profitability link**: billed charges are part of net revenue, and each charge's `cost_amount`
    lands on the cost side (freight names into freight, everything else into other) with its own line
    in the invoice cost trail.

## Known limitation
- SMTP credentials are not configured yet, so every outgoing email is stored in
  **Admin Settings -> Email outbox** instead of being delivered. Adding host/user/password in
  Admin Settings -> Email switches real delivery on with no code change.
- PDF generation uses the browser print dialog (Print / Save as PDF).

## Backlog / next up
- P1: **SMTP credentials** (Admin Settings → Email) so demo/quotation/invoice mails actually leave the
  Outbox. Everything else is built and waiting on this. User chose to stay on the Outbox for now.
- P1: **Directors notify list** is still empty — the Admin fills it in Admin Settings → Email.
- P2: sticker sheet as a real PDF; audit history filters; demo calendar view.
- P2: Recharts logs width(-1) warnings while Analytics mounts (cosmetic only).
- P2: Inventory stock rows are action-only by design (no row-click detail sheet). A read-only product
  detail sheet with its movement history could be added if wanted.
- P2: `DemoDetail.jsx` is ~740 lines; splitting the action dialogs / completion / admin override into
  separate components would ease future edits.

## Seeded accounts
- Admin: ai.jaineel@gmail.com / Admin@123
- Accountant: accounts@megatronixvision.com / Staff@123
- Sales: rohan.sales@megatronixvision.com / Staff@123, ayesha.sales@... / Staff@123
- Telecaller: nikhil.tele@megatronixvision.com / Staff@123
- Store: priya.store@megatronixvision.com / Staff@123

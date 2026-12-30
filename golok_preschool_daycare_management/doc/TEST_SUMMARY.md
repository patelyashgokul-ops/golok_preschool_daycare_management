# Release test summary · 20.0.1.0.0

Odoo 20 Community validation on 29–30 December 2026 used disposable databases and synthetic records. All 100 acceptance IDs passed across the regression and release runs. The final check covered five roles plus a manager without billing permissions.

| Check | Result |
|---|---|
| Fresh module installation | 97 Odoo methods passed, zero errors |
| Same-version update | 97 methods passed again. All 47 compared rows across 18 datasets matched. |
| Five staff roles | Report and invoice checks passed. The manager also held invoicing rights for the financial dashboard. |
| Independent transactions | Competing bookings, extension approvals, handovers and invoice reservations passed after transaction retries. |
| Browser | 11 Chromium views, including 390 × 844 mobile emulation and desktop dashboard drill-downs, passed. |
| Reports | Registration, attendance, pickup and daily summary PDFs passed content checks. |
| Full workflow | Verified pickup after 540 minutes. INR 8,150 invoiced, INR 5,000 reconciled and INR 3,150 due. |

The counts above overlap. Browser and transaction checks supplement the module methods. During additional screenshot capture, simultaneous first sessions for one demo user triggered a native OdooBot chat conflict and a session error. The affected child and guardian screens passed in fresh sessions. Simultaneous first login remains a host-level caveat.

## Report and invoice access

Each user attempted to render four confidential reports for the same child and read the posted invoice. A denial required an access error. The permitted invoice reads returned INR 8,150 total and INR 3,150 outstanding.

| Account | Registration, attendance, pickup and daily summary | Native invoice |
|---|---|---|
| Daycare Admin | Allowed | Denied |
| Centre Manager with daycare accounting and native invoice rights | Allowed | Allowed |
| Receptionist | Denied | Denied |
| Caregiver | Denied | Denied |
| Accountant with native invoice rights | Denied | Allowed |
| Centre Manager without billing rights | Allowed | Denied |

Validation excludes migrations from earlier releases, physical phones and production data.

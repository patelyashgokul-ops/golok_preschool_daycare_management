# Candidate test summary · 20.0.1.0.0

On 29 December 2026 the Odoo 20 Community evaluation used a disposable database and synthetic records. Of 100 acceptance IDs, 99 passed, none failed and one was blocked. T90 has no defined acceptance criterion. Production approval remains pending.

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

The installer and updater ran against the workspace module. The distribution archive was checked by file comparison. Validation excludes migrations from earlier releases, physical phones and production data.

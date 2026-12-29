# From enrolment to payment

Use a test company and synthetic records for training. The dates and amounts below illustrate one day at Little Stars. Installing demo data does not replay this scenario.

## Prepare the centre

1. A system administrator assigns internal users to the appropriate company and daycare groups. Use Daycare Admin for configuration, Centre Manager for approvals, Receptionist for arrivals and pickup, Caregiver for assigned children, and Accountant for billing. The accountant also needs native Odoo invoicing and payment permissions. Use separate accounts to check access.
2. Open Preschool & Daycare → Configuration → Centres. Set the company, unique centre code, name, working days, opening and closing hours, rounding rule, time zone and permitted users. For Little Stars choose Asia/Kolkata, 08:00–20:00. Set the same time zone on training accounts. Record closures under Holidays.
3. Add Age Groups, Activity Types, Meal Types and Ingredients. Under Schedule → Rooms, create Sunshine Room with 12 places and assign its caregiver. Reserve a second room with two places for capacity testing.
4. Configure a service product, accounting journals, payment methods, taxes and currency in Odoo. Under Configuration → Care Plans, choose hourly, half day, full day or monthly full day. Set effective dates, product, currency and rates. Use INR 8,000 monthly plus INR 150 per extra hour for the exercise.

## Enrol a child

Create Aarav Patel under Children → Children. Add guardian Priya Patel, choose the primary guardian, verify the billing contact and grant pickup authorization rights only where documented. Assign the caregiver. Keep restricted allergies, dietary requirements and health instructions in Care Instructions. Avoid copying sensitive details into general notes. Activate the child.

In Children → Care Plan Assignments select the child, plan and effective dates. Confirm the stored price and payer. Changes to a plan do not rewrite an existing assignment. For a new rate, end the previous assignment and start a new one without overlapping dates.

In Pickup → Authorizations record the consenting guardian, collector Rohan Patel, relationship, phone and validity period. Have an authorized reviewer activate the record. Revoke outdated permissions promptly.

## Run a day

| Local time | Action | Check |
|---|---|---|
| Before arrival | Schedule → Bookings, choose Aarav, assignment, room and 29 December 2026, 09:00–17:00. Confirm the booking. | The room has a free place throughout the interval. |
| 09:00 | Reception selects Check In when Aarav arrives. | Today's Attendance shows In Care. |
| 10:00–15:00 | Under Daily Care, plan lunch in Meal Plans and record drawing, food consumed, a 90-minute nap and outdoor play in Care Entries. | Check times, child and room before saving. |
| Before 17:00 | Request an extension to 18:00 under Schedule → Extra Care Requests. The manager reviews the reason and approves. | One approved hour adds INR 150. |
| 18:00 | Reception opens Pickup → Pickup Queue → Verify Pickup and checks the collector's identity and current permission. Select Complete Handover only after verification. | Handover History records Rohan. Attendance closes at 540 minutes. |

Stop if the collector cannot be verified or permission has expired or been revoked. Follow the centre's escalation procedure. Use Append Correction for a handover correction so the original remains available.

## Bill and reconcile

1. In Billing → Charge Preview, select the centre, assignment, period date, invoice date and sales journal. Select Preview Charges. Review the payer, currency, eligibility and source of each charge.
2. Use Create Draft Invoices once. Open Billing → Daycare Invoices and review the lines and tax treatment before posting. For the tax-free example the total is INR 8,150. A monthly charge applies once for the eligible month. Partial months are not automatically prorated.
3. Record INR 5,000 with Odoo's payment workflow and reconcile the receivable. Check for a partial payment and an outstanding INR 3,150. A payment awaiting reconciliation can produce a different status depending on the journal.
4. Compare the posted invoice with the monthly report and outstanding balance. Check live figures separately from date-filtered dashboard totals. Use the centre's time zone for day boundaries.

## Troubleshooting

- **Missing menu or record** — Check company access, group, centre membership and caregiver assignment. Billing also depends on native rights.
- **Booking refused** — Review holidays, operating hours, assignment dates, competing reservations and approved extensions.
- **Charge missing** — Check the selected month, eligibility and existing invoice links before retrying. Review cancellation or credit history with an accountant.
- **PDF layout** — Verify the Odoo PDF renderer and access to report assets from the server. Limit access to downloaded reports.

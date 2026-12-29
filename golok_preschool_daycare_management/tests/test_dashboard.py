import os
from pathlib import Path
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, freeze_time

from .test_billing import BillingFixture
from .test_booking import START


@freeze_time("2026-12-29 03:30:00")
class TestDashboard(BillingFixture, TransactionCase):
    def cards(self, user=None, **filters):
        model = self.env["daycare.centre"].with_user(user or self.manager)
        result = model.dashboard(self.centre.id, **filters)
        for card in result["cards"]:
            records = model.env[card["model"]].search(card["domain"])
            self.assertEqual(len(records), card["count"])
            if card["key"] == "places":
                self.assertEqual(card["value"], sum(records.mapped("available_now")))
            elif card["key"].startswith("balance_"):
                self.assertEqual(float(card["value"].replace(",", "")), sum(records.mapped("amount_residual")))
            else:
                self.assertEqual(card["value"], len(records))
        return {c["key"]: c["value"] for c in result["cards"]}

    def test_t81_live_period(self):
        self.assertEqual(self.cards(), dict(children=3, bookings=0, attendance=0, pickup=0, places=2, extra=0))
        booking = self.check_in(self.assignment, 480)
        self.env["daycare.extra"].with_user(self.reception).create({
            "booking_id": booking.id, "requested_end": "2026-12-29 12:30:00", "reason": "Waiting"})
        self.assertEqual(self.cards(room_id=self.room.id),
                         dict(children=3, bookings=1, attendance=1, pickup=0, places=1, extra=1))
        old = self.cards(start="2026-11-01", end="2026-11-30")
        self.assertEqual((old["bookings"], old["attendance"], old["places"], old["extra"]), (0, 1, 1, 1))
        self.finish(booking)
        self.assertEqual(self.cards()["pickup"], 1)
        self.assertEqual(self.cards(start="2026-12-30", end="2026-12-31")["pickup"], 0)

    def test_t82_scope(self):
        other = self.env["daycare.centre"].create({"name": "Elsewhere", "code": "OTHER-13"})
        with self.assertRaises(AccessError):
            other.with_user(self.manager).dashboard(other.id)
        with self.assertRaises(AccessError):
            self.cards(self.accountant)
        with self.assertRaises(AccessError):
            self.cards(room_id=999999)
        with self.assertRaises(ValidationError):
            self.cards(start="2027-01-01", end="2026-12-01")
        self.assertEqual(self.cards(self.users["caregiver"]), {"children": 0, "places": 2})
        self.assertNotIn("posted", self.cards(self.reception))

    def test_t83_finance(self):
        self.accountant.sudo().write({"group_ids": [Command.link(self.env.ref("account.group_account_invoice").id)]})
        self.assertEqual(self.cards(self.accountant)["posted"], 0)
        journal = self.env["account.journal"].search([
            ("company_id", "=", self.env.company.id), ("type", "=", "sale")], limit=1)
        self.assignment.product_id.write({"taxes_id": [Command.clear()]})
        for index, currency in enumerate((self.env.ref("base.INR"), self.env.ref("base.USD"))):
            assignment = self.assignments[index]
            if index:
                assignment.action_archive()
                assignment.plan_id.write({"currency_id": currency.id})
                assignment = self.env["daycare.plan.assignment"].create({
                    "child_id": assignment.child_id.id, "plan_id": assignment.plan_id.id, "date_start": "2026-12-01"})
            wizard = self.select(assignment)
            wizard.write({"journal_id": journal.id, "invoice_date": START.date()})
            wizard.action_preview()
            action = wizard.action_invoice()
            self.env["account.move"].with_user(self.accountant).browse(action["res_id"]).action_post()
            analysis = self.env["daycare.billing.analysis"].with_user(self.accountant).create({
                "centre_id": self.centre.id, "currency_id": currency.id})
            domain = analysis.action_open()["domain"]
            self.assertEqual(self.env["daycare.charge"].with_user(self.accountant).search(domain).currency_id.id, currency.id)
        self.assertEqual(self.cards(self.accountant, start="2025-01-01", end="2025-01-31"),
                         {"posted": 2, "balance_INR": "8,000.00", "balance_USD": "8,000.00"})

    def test_t84_reports(self):
        booking = self.check_in(self.assignment, 480)
        self.finish(booking)
        visit = booking.attendance_ids
        pickup = self.env["daycare.handover"].search([("attendance_id", "=", visit.id)])
        for key, row, phrase in [("registration", self.assignment.child_id, b"Priya Patel"),
                                 ("attendance", visit, b"480"), ("pickup", pickup, b"Rohan Patel")]:
            report = "golok_preschool_daycare_management." + key + "_pdf"
            engine = self.env["ir.actions.report"]
            with self.assertRaises(AccessError):
                engine.with_user(self.reception)._render_qweb_html(report, row.ids)
            html, _ = engine.with_user(self.manager)._render_qweb_html(report, row.ids)
            self.assertIn(phrase, html)
            self.assertIn(b"Aarav Patel", html)
            if os.getenv("DAYCARE_SAMPLE"):
                with patch.object(type(self.env["ir.qweb"]), "_get_asset_nodes", return_value=[]):
                    pdf, fmt = engine.with_user(self.manager).with_context(force_report_rendering=True)._render_qweb_pdf(
                        report, row.ids)
                self.assertEqual(fmt, "pdf")
                self.assertTrue(pdf.startswith(b"%PDF"))
                Path(os.environ["DAYCARE_SAMPLE"]).with_name(key + "13.pdf").write_bytes(pdf)

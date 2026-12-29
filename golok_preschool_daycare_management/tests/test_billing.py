import logging
from datetime import timedelta

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form, TransactionCase, freeze_time

from .booking_fixture import booking_fixture
from .test_booking import START


_logger = logging.getLogger(__name__)


class BillingFixture:
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.ref("base.INR").active = True
        cls.users, cls.room, cls.assignments = booking_fixture(cls.env, "charges")
        cls.centre = cls.room.centre_id
        cls.manager, cls.reception = cls.users["manager"], cls.users["reception"]
        cls.accountant = cls.users["accountant"]
        cls.preview = cls.env["daycare.billing.preview"].with_user(cls.accountant)
        cls.assignment = cls.assignments[0]

    def select(self, assignment, day=START.date()):
        return self.preview.create({"centre_id": self.centre.id, "assignment_id": assignment.id, "day": day})

    def replace(self, old, kind, rate):
        old.write({"date_end": "2026-12-14"})
        plan = self.env["daycare.plan"].create({
            "centre_id": self.centre.id, "name": kind, "kind": kind, "rate": rate, "extra_rate": 150,
            "product_id": old.product_id.id, "currency_id": old.currency_id.id, "date_start": "2026-12-15"})
        return self.env["daycare.plan.assignment"].create({
            "child_id": old.child_id.id, "plan_id": plan.id, "date_start": "2026-12-15"})

    def check_in(self, assignment, minutes, extra=False):
        booking = self.env["daycare.booking"].with_user(self.reception).create({
            "child_id": assignment.child_id.id, "room_id": self.room.id,
            "assignment_id": assignment.id, "start_at": START, "end_at": START + timedelta(minutes=minutes)})
        booking.with_user(self.manager).action_confirm()
        booking.action_check_in()
        if extra:
            request = self.env["daycare.extra"].with_user(self.reception).create({
                "booking_id": booking.id, "reason": "Approved extension",
                "requested_end": booking.end_at + timedelta(hours=1)})
            request.with_user(self.manager).action_approve()
        return booking

    def finish(self, booking):
        guardian = booking.child_id.sudo().guardian_ids.with_user(self.manager)
        guardian.write({"may_authorize": True})
        auth = self.env["daycare.pickup.authorization"].with_user(self.reception).create({
            "child_id": booking.child_id.id, "guardian_id": guardian.id, "name": "Rohan Patel",
            "phone": "0000000000", "relationship": "Uncle", "evidence": "Consent-29",
            "valid_from": START.date(), "valid_until": START.date()})
        self.env["daycare.pickup.decision"].with_user(self.manager).create({
            "authorization_id": auth.id, "decision": "activate", "reason": "Verified"}).action_apply()
        with freeze_time(booking.approved_end):
            self.env["daycare.pickup"].with_user(self.reception).create({
                "attendance_id": booking.attendance_ids.id, "authorization_id": auth.id,
                "method": "known", "verified": True}).action_handover()


@freeze_time("2026-12-29 03:30:00")
class TestBilling(BillingFixture, TransactionCase):
    def test_t71_demo(self):
        booking = self.check_in(self.assignment, 480, extra=True)
        form = Form(self.preview)
        form.centre_id = self.centre.with_user(self.accountant)
        form.assignment_id = self.assignment.with_user(self.accountant)
        form.day = START.date()
        wizard = form.save()
        wizard.action_preview()
        self.assertEqual(wizard.charge_ids.mapped("kind"), ["monthly"])
        self.finish(booking)
        self.assignment.plan_id.write({"rate": 9000})
        wizard.action_preview()
        rows = wizard.charge_ids
        self.assertEqual(sorted((r.kind, r.quantity, r.rate, r.amount) for r in rows),
                         [("extra", 1, 150, 150), ("monthly", 1, 8000, 8000)])
        self.assertEqual(rows.billing_partner_id.name, "Priya Patel")
        self.assertEqual(rows.product_id.id, self.assignment.product_id.id)
        self.assertEqual(wizard.totals, "INR 8,150.00")
        self.assertEqual(booking.actual_minutes, 540)
        self.assertEqual(booking.base_amount, 0)
        for _ in range(3):
            wizard.action_preview()
            self.assertEqual(set(wizard.charge_ids.ids), set(rows.ids))
        _logger.info("T71 Aarav Patel | 540 minutes | %s pre-tax | %s", wizard.totals, rows.mapped("source_key"))

    def test_t72_replacement(self):
        replacement = self.replace(self.assignment, "monthly", 9100)
        wizard = self.select(replacement)
        wizard.action_preview()
        row = wizard.charge_ids
        self.assertEqual(row.amount, 8000)
        self.assertEqual(row.assignment_id.id, self.assignment.id)
        self.assertEqual((row.period_start.day, row.period_end.day), (1, 31))
        self.assertEqual(row.source_key, f"monthly:{self.centre.company_id.id}:{self.assignment.child_id.id}:2026-12")
        previous = self.select(self.assignment, START.date().replace(day=1))
        previous.action_preview()
        self.assertEqual(previous.charge_ids.ids, row.ids)
        next_month = self.select(replacement, START.date() + timedelta(days=5))
        next_month.action_preview()
        self.assertEqual(next_month.charge_ids.amount, 9100)
        self.assertNotEqual(next_month.charge_ids.id, row.id)
        for state in ("reserved", "billed"):
            row.sudo().write({"state": state})
            wizard.action_preview()
            self.assertFalse(wizard.charge_ids)
            self.assertEqual(self.env["daycare.charge"].search_count([("source_key", "=", row.source_key)]), 1)

    def test_t73_completed_nonmonthly(self):
        self.room.write({'capacity': 3})
        for old, kind, minutes, quantity, rate in zip(self.assignments,
                ("hourly", "half_day", "full_day"), (65, 240, 480), (1.5, 1, 1), (200, 350, 600)):
            old.action_archive()
            assignment = self.replace(old, kind, rate)
            booking = self.check_in(assignment, minutes)
            wizard = self.select(assignment)
            wizard.action_preview()
            self.assertFalse(wizard.charge_ids)
            self.assertTrue(wizard.reviewed)
            self.finish(booking)
            wizard.action_preview()
            row = wizard.charge_ids
            self.assertEqual((row.kind, row.quantity, row.amount), (kind, quantity, rate * quantity))
            self.assertEqual(row.source_key, f"booking:{booking.id}")
            wizard.action_preview()
            self.assertEqual(wizard.charge_ids.id, row.id)

    def test_t74_configuration_and_scope(self):
        wizard = self.select(self.assignment)
        product = self.assignment.product_id
        payer = self.assignment.billing_partner_id
        for record, field, message in [(product, "sale_ok", "service product"), (payer, "active", "billing contact")]:
            record.write({field: False})
            with self.assertRaisesRegex(ValidationError, message):
                wizard.action_preview()
            self.assertFalse(self.env["daycare.charge"].search([("assignment_id", "=", self.assignment.id)]))
            record.write({field: True})
        wizard.action_preview()
        row = wizard.charge_ids
        with self.assertRaises(AccessError):
            row.read(["child_id"])
        with self.assertRaises(AccessError):
            row.write({"amount": 0})
        with self.assertRaises(AccessError):
            wizard.with_user(self.manager).action_preview()
        self.centre.sudo().write({"user_ids": [Command.unlink(self.accountant.id)]})
        with self.assertRaises(AccessError):
            wizard.action_preview()


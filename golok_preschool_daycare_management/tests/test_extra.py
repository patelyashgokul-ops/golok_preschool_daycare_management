from datetime import timedelta
from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form, TransactionCase, freeze_time

from .booking_fixture import booking_fixture
from .test_booking import START


END = START + timedelta(hours=8)


@freeze_time("2026-12-29 03:30:00")
class TestExtraCare(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.users, cls.room, cls.assignments = booking_fixture(cls.env, "extension")
        cls.reception = cls.users["reception"]
        cls.manager = cls.users["manager"]
        cls.requests = cls.env["daycare.extra"].with_user(cls.reception)
        cls.ledger = cls.env["daycare.charge"].with_user(cls.users["accountant"])

    def reserve(self, index=0, start=START, end=END, confirm=True, assignment=None):
        assignment = assignment or self.assignments[index]
        b = self.env["daycare.booking"].with_user(self.reception).create({
            "child_id": assignment.child_id.id, "room_id": self.room.id,
            "assignment_id": assignment.id, "start_at": start, "end_at": end,
        })
        if confirm:
            b.with_user(self.manager).action_confirm()
        return b

    def request(self, booking, minutes=60, reason="Guardian requested extra time"):
        return self.requests.create({"booking_id": booking.id, "reason": reason,
                                     "requested_end": END + timedelta(minutes=minutes)})

    def test_t51_demo(self):
        b = self.reserve()
        b.action_check_in()
        form = Form(self.requests.with_context(default_booking_id=b.id))
        form.requested_end = END + timedelta(hours=1)
        form.reason = "Family request"
        request = form.save()
        self.assertEqual(request.state, "pending")
        self.assertEqual(request.create_uid.id, self.reception.id)
        self.assertEqual(b.approved_end, END)
        self.assertFalse(self.ledger.search([]))
        self.assignments[0].plan_id.write({"extra_rate": 500, "rounding": "60"})
        with freeze_time("2026-12-29 10:00:00"):
            request.with_user(self.manager).action_approve()
        self.assertEqual(request.decision_by.id, self.manager.id)
        self.assertEqual(request.decision_at, END - timedelta(minutes=90))
        self.assertEqual((request.original_end, b.end_at, b.approved_end), (END, END, END + timedelta(hours=1)))
        self.assertEqual((request.minutes, request.billed_minutes, request.amount), (60, 60, 150))
        charge = self.ledger.search([])
        self.assertEqual((charge.amount, charge.rate, charge.state), (150, 150, "unbilled"))
        self.assertEqual(charge.source_key, f"extra:{request.id}")
        self.assertEqual(charge.billing_partner_id.name, "Priya Patel")
        self.assertEqual(charge.currency_id.name, "INR")
        self.assertEqual(b.base_amount, 0)
        with freeze_time("2026-12-29 12:00:00"):
            self.assertFalse(b.late_pickup)
        with self.assertRaises(ValidationError):
            request.with_user(self.manager).action_approve()
        self.assertEqual(self.ledger.search_count([]), 1)

    def test_t52_rounding(self):
        b = self.reserve()
        for total, added, billed, expected in [(20, 20, 30, 75), (30, 10, 0, 0), (60, 30, 30, 75)]:
            request = self.request(b, total)
            request.with_user(self.manager).action_approve()
            self.assertEqual((request.minutes, request.billed_minutes, request.amount), (added, billed, expected))
        rows = self.ledger.search([], order="id")
        self.assertEqual(rows.mapped("amount"), [75, 0, 75])
        self.assertEqual(rows.mapped("state"), ["unbilled", "zero", "unbilled"])
        self.assertEqual(sum(rows.mapped("amount")), 150)
        other = self.assignments[1]
        other.action_archive()
        other.plan_id.write({"rounding": "60"})
        new = self.env["daycare.plan.assignment"].create({
            "child_id": other.child_id.id, "plan_id": other.plan_id.id, "date_start": "2026-12-01"})
        other_booking = self.reserve(assignment=new)
        for total, expected in [(1, 150), (60, 0), (61, 150)]:
            request = self.request(other_booking, total)
            request.with_user(self.manager).action_approve()
            self.assertEqual(request.amount, expected)

    def test_t53_rejection_and_roles(self):
        b = self.reserve()
        request = self.request(b)
        with self.assertRaises(AccessError):
            request.action_approve()
        with self.assertRaises(AccessError):
            request.write({"state": "approved"})
        with self.assertRaises(AccessError):
            self.requests.create({"booking_id": b.id, "reason": "Forged", "state": "approved",
                                  "requested_end": END + timedelta(minutes=15)})
        for role in ("caregiver", "accountant"):
            with self.assertRaises(AccessError):
                request.with_user(self.users[role]).read(["reason"])
        request.with_user(self.manager).action_reject()
        self.assertEqual(request.state, "rejected")
        self.assertTrue(request.decision_at)
        self.assertEqual(b.approved_end, END)
        self.assertFalse(self.ledger.search([]))
        with self.assertRaises(ValidationError):
            request.with_user(self.manager).action_approve()
        with self.assertRaises(AccessError):
            self.ledger.create({"source_key": "fake"})
        with self.assertRaises(AccessError):
            self.ledger.with_user(self.reception).search([])

    def test_t54_time_and_conflicts(self):
        draft = self.reserve(confirm=False)
        with self.assertRaises(ValidationError):
            self.request(draft)
        b = self.reserve()
        for bad in (-1, 0, 181, 1440):
            with self.assertRaises(ValidationError):
                self.request(b, bad)
        with self.assertRaises(ValidationError):
            self.request(b, reason="  ")
        request = self.request(b)
        self.reserve(1, END, END + timedelta(hours=1))
        self.reserve(2, END, END + timedelta(hours=1))
        with self.assertRaisesRegex(ValidationError, "capacity"):
            request.with_user(self.manager).action_approve()
        self.assertEqual(request.state, "pending")
        self.assertEqual(b.approved_end, END)
        self.assertFalse(self.ledger.search([]))
        self.room.write({"capacity": 3})
        self.reserve(0, END, END + timedelta(hours=1))
        with self.assertRaisesRegex(ValidationError, "child"):
            request.with_user(self.manager).action_approve()
        self.assertFalse(self.ledger.search([]))

    def test_t55_overrun_and_atomicity(self):
        b = self.reserve()
        b.action_check_in()
        with freeze_time("2026-12-29 11:45:00"):
            self.assertTrue(b.late_pickup)
            self.assertFalse(self.ledger.search([]))
            request = self.request(b)
            with patch.object(type(self.ledger), "_record_extra", side_effect=ValidationError("Ledger failed")):
                with self.assertRaisesRegex(ValidationError, "Ledger failed"):
                    request.with_user(self.manager).action_approve()
            self.assertEqual(request.state, "pending")
            self.assertEqual(b.approved_end, END)
            self.assertFalse(self.ledger.search([]))
            request.with_user(self.manager).action_reject()
            self.assertTrue(b.late_pickup)
            self.assertFalse(self.ledger.search([]))

    def test_t56_ledger_scope_and_stale_request(self):
        b = self.reserve(start=START + timedelta(hours=1))
        request = self.request(b)
        stale = self.request(b, 90)
        request.with_user(self.manager).action_approve()
        with self.assertRaises(ValidationError):
            stale.with_user(self.manager).action_approve()
        charge = self.ledger.search([])
        with self.assertRaises(AccessError):
            charge.write({"state": "billed"})
        with self.assertRaises(AccessError):
            charge.unlink()
        with self.assertRaises(AccessError):
            charge.read(["extra_id"])
        self.room.centre_id.sudo().write({"user_ids": [(3, self.users["accountant"].id)]})
        with self.assertRaises(AccessError):
            charge.read(["amount"])
        self.env["daycare.booking.change"].with_user(self.manager).create({
            "booking_id": b.id, "operation": "cancel", "reason": "Changed plans",
        }).action_apply()
        self.assertEqual(charge.sudo().state, "void")
        self.assertEqual(request.state, "superseded")
        self.assertEqual(b.approved_end, END)

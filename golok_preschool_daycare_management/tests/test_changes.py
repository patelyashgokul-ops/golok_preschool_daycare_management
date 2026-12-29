from datetime import date, datetime, timedelta
from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form, TransactionCase, freeze_time

from .booking_fixture import booking_fixture
from .test_booking import START


class TestBookingChanges(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.users, cls.room, cls.assignments = booking_fixture(cls.env, "changes")
        cls.manager = cls.users["manager"]
        cls.target = cls.room.copy({"code": "TARGET", "name": "Rainbow Room", "capacity": 1})
        cls.bookings = cls.env["daycare.booking"].with_user(cls.manager)
        cls.changes = cls.env["daycare.booking.change"].with_user(cls.manager)
        cls.generators = cls.env["daycare.booking.generate"].with_user(cls.manager)

    def reserve(self, index=0, room=None, start=START, hours=8):
        assignment = self.assignments[index]
        booking = self.bookings.create({
            "child_id": assignment.child_id.id, "assignment_id": assignment.id,
            "room_id": (room or self.room).id, "start_at": start, "end_at": start + timedelta(hours=hours),
        })
        booking.action_confirm()
        return booking

    def change(self, booking, operation, reason="Family request", **kw):
        return self.changes.create(dict(booking_id=booking.id, reason=reason, operation=operation, **kw)).action_apply()

    def generation(self, first="2026-12-28", last="2027-01-03", **kw):
        return self.generators.create(dict({
            "child_id": self.assignments[0].child_id.id, "assignment_id": self.assignments[0].id,
            "room_id": self.target.id, "date_start": first, "date_end": last,
        }, **kw))

    @freeze_time("2026-12-29 06:30:00")
    def test_t34_active_transfer(self):
        booking = self.reserve()
        self.reserve(1, self.target, hours=2)
        now = START + timedelta(hours=3)
        self.change(booking, "transfer", room_id=self.target.id)
        self.assertEqual(booking.room_id, self.target)
        self.assertEqual(booking.room_since, now)
        self.assertEqual(booking.start_at, START)
        self.assertEqual(booking.minutes, 480)
        self.assertEqual(booking.change_ids.old_room_id, self.room)
        self.assertEqual(booking.change_ids.segment_end, now)
        self.assertEqual(self.bookings._room_intervals(self.room, START, booking.end_at), [(START, now)])
        self.assertEqual(self.bookings._room_intervals(self.target, now, booking.end_at), [(now, booking.end_at)])
        self.assertFalse(self.bookings._room_intervals(self.room, now, booking.end_at))
        self.assertEqual(booking.change_ids.actor_id.id, self.manager.id)
        self.assertEqual(booking.change_ids.rate, 8000)
        with self.assertRaises(AccessError):
            booking.change_ids.write({"reason": "Tamper"})

    @freeze_time("2026-12-22")
    def test_t40_reschedule(self):
        booking = self.reserve()
        original = (booking.start_at, booking.end_at, booking.base_amount)
        self.assignments[0].plan_id.write({"rate": 9000})
        new_start = START + timedelta(days=1)
        new_end = new_start + timedelta(hours=6)
        form = Form(self.changes.with_context(default_booking_id=booking.id))
        form.operation = "reschedule"
        form.start_at = new_start
        form.end_at = new_end
        form.reason = "Changed day"
        form.save().action_apply()
        event = booking.change_ids
        self.assertEqual((event.old_start, event.old_end, event.old_amount), original)
        self.assertEqual((booking.start_at, booking.end_at, booking.minutes), (new_start, new_end, 360))
        self.assertEqual((event.rate, event.extra_rate, event.reason), (8000, 150, "Changed day"))
        self.assertEqual(booking.base_amount, 0)
        with self.assertRaises(ValidationError):
            self.change(booking, "reschedule", start_at=START, end_at=START + timedelta(hours=11))
        self.assertEqual(booking.start_at, new_start)
        self.assertEqual(len(booking.change_ids), 1)
        with self.assertRaises(AccessError):
            booking.write({"start_at": START})

    @freeze_time("2026-12-22")
    def test_t41_cancel(self):
        booking = self.reserve(room=self.target)
        with self.assertRaises(ValidationError):
            self.change(booking, "cancel", "  ")
        with self.assertRaises(AccessError):
            self.changes.with_user(self.users["reception"]).create({
                "booking_id": booking.id, "operation": "cancel", "reason": "Unauthorized"}).action_apply()
        self.change(booking, "cancel")
        self.assertEqual(booking.state, "cancelled")
        self.assertEqual(booking.change_ids.reason, "Family request")
        self.assertEqual(self.reserve(1, self.target).state, "confirmed")
        with self.assertRaises(ValidationError):
            self.change(booking, "transfer", room_id=self.room.id)
        with self.assertRaises(AccessError):
            booking.change_ids.with_user(self.users["reception"]).read(["reason"])

    @freeze_time("2026-12-29 11:30:00")
    def test_t42_no_show(self):
        booking = self.reserve()
        with self.assertRaises(ValidationError):
            self.change(booking, "no_show")
        with self.assertRaises(ValidationError):
            self.change(booking, "cancel")
        with self.assertRaises(ValidationError):
            self.change(booking, "reschedule", start_at=START + timedelta(days=1),
                        end_at=START + timedelta(days=1, hours=1))
        with freeze_time("2026-12-29 11:31:00"):
            with patch.object(type(booking), "_open_presence", return_value=[(booking.id, START, booking.end_at)]):
                with self.assertRaises(ValidationError):
                    self.change(booking, "no_show")
            self.change(booking, "no_show", "No arrival")
            self.assertEqual(booking.state, "no_show")
            self.assertEqual(booking.change_ids.reason, "No arrival")
            with self.assertRaises(ValidationError):
                self.change(booking, "no_show")

    @freeze_time("2026-12-22")
    def test_t43_full_room_rollback(self):
        booking = self.reserve()
        self.reserve(1, self.target)
        with self.assertRaisesRegex(ValidationError, "capacity"):
            self.change(booking, "transfer", room_id=self.target.id)
        self.assertEqual(booking.room_id, self.room)
        self.assertFalse(booking.change_ids)
        self.assertEqual(booking.state, "confirmed")
        available = self.room.copy({"code": "FREE"})
        self.change(booking, "transfer", room_id=available.id)
        self.assertFalse(booking.room_since)
        self.assertEqual(booking.room_id, available)
        self.assertFalse(self.bookings._room_intervals(self.room, START, booking.end_at))

    @freeze_time("2026-12-22")
    def test_t44_repeat(self):
        self.env["daycare.holiday"].create({
            "name": "Holiday", "centre_id": self.room.centre_id.id, "date": "2027-01-01"})
        self.reserve(1, self.target)
        wizard = self.generation()
        wizard.action_generate()
        self.assertIn("Confirmed 3", wizard.summary)
        self.assertIn("closed 3", wizard.summary)
        self.assertIn("2026-12-29", wizard.summary)
        self.assertIn("capacity", wizard.summary)
        child_bookings = self.bookings.search([("child_id", "=", wizard.child_id.id)])
        self.assertEqual(len(child_bookings), 3)
        self.assertEqual(set(child_bookings.mapped("state")), {"confirmed"})
        self.assertEqual(sum(child_bookings.mapped("base_amount")), 0)
        self.change(child_bookings[0], "cancel")
        self.generation().action_generate()
        self.assertEqual(self.bookings.search([("child_id", "=", wizard.child_id.id)]), child_bookings)
        with self.assertRaises(AccessError):
            self.generators.with_user(self.users["reception"]).create({
                "child_id": wizard.child_id.id, "assignment_id": wizard.assignment_id.id,
                "room_id": self.target.id, "date_start": "2026-12-29", "date_end": "2026-12-30",
            }).action_generate()

    @freeze_time("2026-12-22")
    def test_t96_month_boundary(self):
        self.room.centre_id.sudo().write({"tz": "Pacific/Kiritimati"})
        form = Form(self.generators.with_context(tz="America/Los_Angeles"))
        form.child_id = self.assignments[0].child_id
        form.assignment_id = self.assignments[0]
        form.room_id = self.room
        form.date_start = date(2027, 1, 1)
        form.date_end = date(2027, 1, 1)
        wizard = form.save()
        wizard.action_generate()
        booking = self.bookings.search([("child_id", "=", wizard.child_id.id)])
        self.assertEqual(booking.start_at, datetime(2026, 12, 31, 19))
        self.assertEqual(booking.end_at, datetime(2027, 1, 1, 3))
        self.assertEqual(booking.generated_date, date(2027, 1, 1))
        self.assertEqual(booking.care_date, booking.generated_date)
        self.assertEqual(booking.minutes, 480)
        self.assertEqual(booking.base_amount, 0)

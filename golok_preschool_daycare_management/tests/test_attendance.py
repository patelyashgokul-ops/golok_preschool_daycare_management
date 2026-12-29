from datetime import timedelta
from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, freeze_time

from .booking_fixture import booking_fixture
from .test_booking import START


class TestAttendance(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.users, cls.room, cls.assignments = booking_fixture(cls.env, "attend")
        cls.reception = cls.users["reception"]
        cls.manager = cls.users["manager"]
        cls.bookings = cls.env["daycare.booking"].with_user(cls.reception)
        cls.visits = cls.env["daycare.attendance"].with_user(cls.reception)

    def reserve(self, index=0, hours=8, start=START, room=None, confirm=True):
        assignment = self.assignments[index]
        booking = self.bookings.create({
            "child_id": assignment.child_id.id, "assignment_id": assignment.id,
            "room_id": (room or self.room).id, "start_at": start, "end_at": start + timedelta(hours=hours),
        })
        if confirm:
            booking.with_user(self.manager).action_confirm()
        return booking

    def transfer(self, booking, destination):
        self.env["daycare.booking.change"].with_user(self.manager).create({
            "booking_id": booking.id, "operation": "transfer", "room_id": destination.id,
            "reason": "Room allocation",
        }).action_apply()

    @freeze_time("2026-12-29 03:35:00")
    def test_t45_arrival(self):
        booking = self.reserve()
        self.assertEqual(booking.attendance_state, "expected")
        today = self.bookings.with_context(tz="America/Los_Angeles").search([("centre_today", "=", True)])
        self.assertIn(booking, today)
        booking.with_context(default_arrival=START, default_checked_in_by=self.manager.id).action_check_in()
        self.assertEqual(booking.attendance_state, "in_care")
        self.assertEqual(booking.arrival, START + timedelta(minutes=5))
        self.assertTrue(booking.late_arrival)
        self.assertFalse(booking.late_pickup)
        self.assertEqual(booking.approved_end, booking.end_at)
        self.assertEqual(booking.checked_in_by.id, self.reception.id)
        self.assertEqual(self.room.present_now, 1)
        self.assertEqual(self.room.reserved_now, 1)
        with self.assertRaises(ValidationError):
            booking.action_check_in()
        self.assertEqual(self.visits.search_count([("booking_id", "=", booking.id)]), 1)
        visit = booking.attendance_ids
        with self.assertRaises(AccessError):
            visit.write({"departure": START + timedelta(hours=1)})
        with self.assertRaises(AccessError):
            visit.unlink()
        with self.assertRaises(AccessError):
            self.visits.create({"booking_id": booking.id})
        with self.assertRaises(AccessError):
            visit._close_for_handover(None)
        with self.assertRaises(AccessError):
            visit.with_context(verified=True, handover_id=123)._close_for_handover(True)
        with self.assertRaises(AccessError):
            booking.write({"attendance_state": "completed"})
        for role in ("accountant", "caregiver"):
            with self.assertRaises(AccessError):
                visit.with_user(self.users[role]).read(["arrival"])
        self.assertFalse(visit.departure)
        self.assertIn(booking, self.bookings.search([("attendance_state", "=", "in_care")]))
        self.assertNotIn(booking, self.bookings.search([("attendance_state", "=", "expected")]))

    @freeze_time("2026-12-29 03:30:00")
    def test_t46_invalid_and_duplicate(self):
        draft = self.reserve(confirm=False)
        with self.assertRaises(ValidationError):
            draft.action_check_in()
        future = self.reserve(start=START + timedelta(days=1))
        with self.assertRaises(ValidationError):
            future.action_check_in()
        self.assertNotIn(future, self.bookings.search([("centre_today", "=", True)]))
        expired = self.reserve(1, hours=1, start=START - timedelta(hours=1))
        with self.assertRaises(ValidationError):
            expired.action_check_in()
        first = self.reserve(hours=1)
        second = self.reserve(start=START + timedelta(hours=1), hours=2)
        with self.assertRaises(AccessError):
            first.with_user(self.manager).action_check_in()
        first.action_check_in()
        self.assertFalse(first.late_arrival)
        with self.assertRaises(ValidationError):
            second.action_check_in()
        with freeze_time("2026-12-29 04:40:00"):
            with self.assertRaisesRegex(ValidationError, "already in care"):
                second.action_check_in()
            self.assertTrue(first.late_pickup)
            self.assertEqual(self.visits.search_count([]), 1)
            with self.assertRaises(ValidationError):
                self.assignments[0].action_archive()
        with freeze_time("2026-12-29 08:00:00"):
            with self.assertRaises(ValidationError):
                first.child_id.with_user(self.manager).action_archive()
        with freeze_time("2026-12-30 03:30:00"):
            self.assertIn(first, self.bookings.search(["|", ("centre_today", "=", True),
                                                       ("attendance_state", "=", "in_care")]))
            with self.assertRaises(ValidationError):
                first.child_id.with_user(self.manager).action_archive()
        self.room.centre_id.sudo().write({"user_ids": [(3, self.reception.id)]})
        with self.assertRaises(AccessError):
            first.attendance_ids.read(["arrival"])
        with self.assertRaises(AccessError):
            second.action_check_in()

    @freeze_time("2026-12-29 03:30:00")
    def test_t47_live_occupancy_and_transfer(self):
        target = self.room.copy({"name": "Next", "code": "NEXT", "capacity": 1})
        full = self.room.copy({"name": "Full", "code": "FULL", "capacity": 1})
        self.reserve(1, room=full)
        booking = self.reserve(hours=1)
        booking.action_check_in()
        next_child = self.reserve(2, room=target, start=START + timedelta(hours=1), hours=2)
        with freeze_time("2026-12-29 04:00:00"):
            with self.assertRaisesRegex(ValidationError, "capacity"):
                self.transfer(booking, full)
            self.assertEqual(booking.attendance_ids.room_id.id, self.room.id)
            self.transfer(booking, target)
            self.assertEqual(booking.attendance_ids.room_id.id, target.id)
            self.assertEqual(booking.attendance_ids.arrival_room_id.id, self.room.id)
            self.assertEqual(self.room.present_now, 0)
            self.assertEqual(target.present_now, 1)
            self.assertEqual(target.reserved_now, 1)
        with freeze_time("2026-12-29 05:00:00"):
            self.assertTrue(booking.late_pickup)
            with self.assertRaisesRegex(ValidationError, "capacity"):
                next_child.action_check_in()
            self.assertTrue(target.conflict)
            later = self.reserve(2, hours=1, start=START + timedelta(hours=3), room=target, confirm=False)
            with self.assertRaisesRegex(ValidationError, "capacity"):
                later.with_user(self.manager).action_confirm()
            with self.assertRaises(ValidationError):
                self.env["daycare.booking.change"].with_user(self.manager).create({
                    "booking_id": booking.id, "operation": "no_show", "reason": "Invalid",
                }).action_apply()
            self.transfer(booking, self.room)
            self.assertEqual(booking.attendance_ids.room_id.id, self.room.id)
            later.with_user(self.manager).action_confirm()
            self.assertEqual(target.present_now, 0)
            self.assertEqual(self.room.present_now, 1)
            next_child.action_check_in()
            self.assertEqual(target.present_now, 1)
            self.assertFalse(target.conflict)

    @freeze_time("2026-12-29 03:30:00")
    def test_internal_close_fixture(self):
        booking = self.reserve()
        booking.action_check_in()
        visit = booking.attendance_ids
        evidence = object()
        with freeze_time("2026-12-29 12:30:00"), patch.object(
                type(visit), "_verify_handover", lambda record, proof: proof is evidence):
            visit._close_for_handover(evidence)
            self.assertEqual(visit.closed_by.id, self.reception.id)
            self.assertEqual(visit.actual_minutes, 540)
            self.assertEqual(booking.actual_minutes, 540)
            self.assertEqual(booking.attendance_state, "completed")
            self.assertEqual(self.room.present_now, 0)
            self.assertTrue(booking.late_pickup)
            with self.assertRaises(ValidationError):
                visit._close_for_handover(evidence)
            with self.assertRaises(ValidationError):
                booking.action_check_in()
            with self.assertRaises(ValidationError):
                self.transfer(booking, self.room.copy({"code": "LOCKED"}))
            with self.assertRaises(AccessError):
                visit.with_user(self.manager).write({"arrival": START + timedelta(hours=1)})

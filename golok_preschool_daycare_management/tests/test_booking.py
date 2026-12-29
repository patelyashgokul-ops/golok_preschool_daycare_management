from datetime import date, datetime, timedelta
from unittest.mock import patch

from psycopg2.errors import UniqueViolation

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form, TransactionCase, freeze_time
from odoo.tools import mute_logger

from .booking_fixture import booking_fixture


START = datetime(2026, 12, 29, 3, 30)


class TestDaycareBooking(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.users, cls.room, cls.assignments = booking_fixture(cls.env, "schedule")
        cls.manager = cls.users["manager"]
        cls.reception = cls.users["reception"]
        cls.drafts = cls.env["daycare.booking"].with_user(cls.reception)
        cls.centre = cls.room.centre_id

    def values(self, index=0, start=0, end=480, **kw):
        assignment = self.assignments[index]
        return dict({"child_id": assignment.child_id.id, "assignment_id": assignment.id,
                     "room_id": self.room.id, "start_at": START + timedelta(minutes=start),
                     "end_at": START + timedelta(minutes=end)}, **kw)

    def book(self, *args, **kw):
        return self.drafts.create(self.values(*args, **kw)).with_user(self.manager)

    def test_t28_room(self):
        self.assertEqual(self.room.code, "SUN")
        with self.assertRaises(ValidationError):
            self.room.write({"capacity": 0})
        with self.assertRaises(ValidationError):
            self.room.write({"caregiver_id": self.reception.id})
        with mute_logger("odoo.sql_db"), self.assertRaises((UniqueViolation, ValidationError)):
            self.room.copy({"code": " sun "})
        with self.assertRaises(AccessError):
            self.room.with_user(self.reception).write({"capacity": 3})

    def test_t29_draft_form(self):
        form = Form(self.drafts)
        form.child_id = self.assignments[0].child_id
        form.assignment_id = self.assignments[0]
        form.room_id = self.room
        form.start_at = START
        form.end_at = START + timedelta(hours=8)
        draft = form.save()
        self.assertTrue(draft.name.startswith("BK/"))
        self.assertEqual(draft.state, "draft")
        self.assertEqual(draft.minutes, 480)
        self.assertEqual(draft.care_date, date(2026, 12, 29))
        self.assertEqual(draft.base_amount, 0)
        draft.with_user(self.manager).action_confirm()
        self.assertEqual(draft.confirmed_by.id, self.manager.id)
        self.assertTrue(draft.confirmed_at)

    def test_t30_time(self):
        for start, end in ((0, 0), (60, 0)):
            with self.assertRaises(ValidationError):
                self.book(0, start, end)
        for start, end in ((-61, 0), (400, 661), (0, 481), (870, 930), (-2880, -2700)):
            with self.assertRaises(ValidationError):
                self.book(0, start, end).action_confirm()
        self.env["daycare.holiday"].create({"name": "Closed", "centre_id": self.centre.id, "date": START.date()})
        with self.assertRaises(ValidationError):
            self.book().action_confirm()

    def test_t31_assignment(self):
        with self.assertRaises(ValidationError):
            self.book(assignment_id=self.assignments[1].id)
        draft = self.book()
        self.assignments[0].write({"date_end": "2026-12-28"})
        with self.assertRaises(ValidationError):
            draft.action_confirm()
        other = self.book(1)
        self.assignments[1].child_id.action_archive()
        with self.assertRaises(ValidationError):
            other.action_confirm()
        last = self.book(2)
        self.assignments[2].action_archive()
        with self.assertRaises(ValidationError):
            last.action_confirm()

    @freeze_time("2026-12-29 04:00:00")
    def test_t32_capacity(self):
        self.book().action_confirm()
        self.book(1).action_confirm()
        third = self.book(2, 30, 31)
        with self.assertRaisesRegex(ValidationError, "capacity"):
            third.action_confirm()
        self.assertEqual(third.state, "draft")
        self.assertEqual(self.room.reserved_now, 2)
        with self.assertRaises(ValidationError):
            self.room.write({"capacity": 1})
        with self.assertRaises(ValidationError):
            self.assignments[0].child_id.action_archive()
        with self.assertRaises(ValidationError):
            self.assignments[1].action_archive()

    def test_t33_child_overlap(self):
        self.book(0, 0, 60).action_confirm()
        another = self.room.copy({"code": "ALTERNATE"})
        with self.assertRaisesRegex(ValidationError, "child"):
            self.book(0, 59, 120, room_id=another.id).action_confirm()
        self.book(0, 60, 120, room_id=another.id).action_confirm()

    def test_t35_peak_not_daily_total(self):
        self.book(0, 0, 120).action_confirm()
        self.book(1, 120, 240).action_confirm()
        self.book(2, 0, 240).action_confirm()
        with self.assertRaisesRegex(ValidationError, "capacity"):
            self.book(0, 120, 180).action_confirm()

    def test_t36_direct_write(self):
        with self.assertRaises(AccessError):
            self.drafts.create(self.values(state="confirmed"))
        b = self.drafts.with_context(default_state="confirmed", default_base_amount=999,
                                     default_minutes=1).create(self.values())
        self.assertEqual(b.state, "draft")
        self.assertEqual((b.minutes, b.base_amount), (480, 0))
        with self.assertRaises(AccessError):
            b.action_confirm()
        with self.assertRaises(AccessError):
            b.write({"state": "confirmed"})
        b.with_user(self.manager).action_confirm()
        with self.assertRaises(ValidationError):
            b.with_user(self.manager).action_confirm()
        for user in (self.reception, self.manager):
            with self.assertRaises(AccessError):
                b.with_user(user).write({"end_at": START + timedelta(hours=1)})
            with self.assertRaises(AccessError):
                b.with_user(user).unlink()

    def test_t37_scope(self):
        draft = self.book()
        for role in ("accountant", "caregiver"):
            with self.assertRaises(AccessError):
                draft.with_user(self.users[role]).read(["name"])
        other = self.env["daycare.centre"].create({"name": "Unassigned", "code": "REMOTE"})
        age = self.env["daycare.age.group"].create({"name": "Foreign", "centre_id": other.id, "max_months": 80})
        with self.assertRaises(ValidationError):
            self.room.sudo().write({"age_group_id": age.id})
        self.centre.sudo().write({"user_ids": [(3, self.manager.id)]})
        with self.assertRaises(AccessError):
            draft.action_confirm()

    @freeze_time("2026-12-29 05:00:00")
    def test_t38_overdue_presence(self):
        departed = self.book(0, 0, 60)
        departed.action_confirm()
        self.book(1, 60, 180).action_confirm()
        self.room.write({"capacity": 2})
        candidate = self.book(2, 90, 180)

        def still_here(model, room=None, child=None):
            if room or child.id == departed.child_id.id:
                return [(departed.id, START, departed.end_at)]
            return []

        with patch.object(type(candidate), "_open_presence", still_here):
            self.assertEqual(self.room.reserved_now, 2)
            with self.assertRaisesRegex(ValidationError, "capacity"):
                candidate.action_confirm()
        candidate.action_confirm()
        with patch.object(type(candidate), "_open_presence", still_here):
            self.room.invalidate_recordset(["conflict", "reserved_now"])
            self.assertTrue(self.room.conflict)
            self.assertEqual(self.room.reserved_now, 3)

    def test_t39_snapshot(self):
        assignment = self.assignments[0]
        assignment.action_archive()
        plan = assignment.plan_id
        plan.write({"kind": "hourly", "duration": 1, "rate": 200})
        hourly = self.env["daycare.plan.assignment"].create({
            "child_id": assignment.child_id.id, "plan_id": plan.id, "date_start": "2026-12-01"})
        plan.write({"rate": 350})
        booking = self.book(0, 0, 180, assignment_id=hourly.id)
        booking.action_confirm()
        self.assertEqual(booking.base_amount, 600)
        self.assertEqual(booking.minutes, 180)
        self.assertEqual(self.book(1).base_amount, 0)

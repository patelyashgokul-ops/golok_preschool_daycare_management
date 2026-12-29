import os
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from psycopg2.errors import UniqueViolation

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form, TransactionCase, freeze_time
from odoo.tools import mute_logger

from .booking_fixture import booking_fixture
from .test_booking import START


REPORT = "golok_preschool_daycare_management.daily_summary"


@freeze_time("2026-12-29 11:30:00")
class TestDaily(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.users, cls.room, assignments = booking_fixture(cls.env, "daily")
        cls.carer = cls.users["caregiver"]
        cls.manager = cls.users["manager"]
        cls.carer.sudo().write({"name": "Demo Caregiver"})
        cls.child = assignments[0].child_id
        cls.other = assignments[1].child_id
        cls.child.write({"caregiver_ids": [Command.link(cls.carer.id)]})
        cls.centre = cls.room.centre_id
        cls.booking = cls.env["daycare.booking"].with_user(cls.users["reception"]).create({
            "child_id": cls.child.id, "room_id": cls.room.id, "assignment_id": assignments[0].id,
            "start_at": START, "end_at": START + timedelta(hours=8)})
        cls.booking.with_user(cls.manager).action_confirm()
        with freeze_time(START):
            cls.booking.action_check_in()
        cls.entries = cls.env["daycare.daily"].with_user(cls.carer)
        cls.plans = cls.env["daycare.meal"].with_user(cls.carer)
        cls.lunch = cls.env["daycare.meal.type"].create({"centre_id": cls.centre.id, "name": "Lunch"})
        cls.rice = cls.env["daycare.ingredient"].create({"centre_id": cls.centre.id, "name": "Rice"})
        cls.plan = {"room_id": cls.room.id, "menu": "Rice and vegetables", "meal_type_id": cls.lunch.id,
                    "ingredient_ids": [Command.link(cls.rice.id)], "serve_at": START + timedelta(hours=3)}
        cls.meal = cls.plans.create(cls.plan)
        for model, text in [("allergy", "Reported peanut allergy"), ("dietary", "Vegetarian")]:
            cls.env["daycare." + model].create({"child_id": cls.child.id, "instruction": text, "notes": "Private detail"})

    def event(self, kind, minutes, **values):
        return self.entries.create(dict({"child_id": self.child.id, "room_id": self.room.id,
                                         "kind": kind, "occurred_at": START + timedelta(minutes=minutes)}, **values))

    @mute_logger("odoo.sql_db")
    def test_t58_meal(self):
        self.assertEqual(self.meal.care_date, START.date())
        with self.assertRaises(UniqueViolation), self.env.cr.savepoint():
            self.plans.create(self.plan)
        with self.assertRaises(ValidationError):
            self.event("meal", 160, meal_id=self.meal.id, consumption="all")
        row = self.event("meal", 180, meal_id=self.meal.id, consumption="some")
        self.assertEqual(row.with_user(self.manager).attendance_id.id, self.booking.attendance_ids.id)
        with self.assertRaises(UniqueViolation), self.env.cr.savepoint():
            self.event("meal", 195, meal_id=self.meal.id, consumption="all")
        with self.assertRaises(ValidationError):
            self.meal.with_user(self.manager).write({"menu": "Replacement"})

    def test_t59_review(self):
        form = Form(self.entries)
        form.child_id = self.child.with_user(self.carer)
        form.room_id = self.room.with_user(self.carer)
        form.kind = "meal"
        form.meal_id = self.meal
        for text in ("Reported peanut allergy", "Vegetarian", "Rice", "Unknown ingredients", "not verified"):
            self.assertIn(text, form.warning)
        self.assertNotIn("Private detail", form.warning)
        form.consumption = "withheld"
        self.assertEqual(form.save().consumption, "withheld")

    def test_t60_nap(self):
        for end in (190, 200, 500):
            with self.assertRaises(ValidationError):
                self.event("nap", 200, nap_end=START + timedelta(minutes=end))
        row = self.event("nap", 210, nap_end=START + timedelta(minutes=300))
        self.assertEqual(row.minutes, 90)
        with self.assertRaises(ValidationError):
            self.event("nap", 290, nap_end=START + timedelta(minutes=320))
        with self.assertRaises(ValidationError):
            self.event("note", -1, notes="Before arrival")
        with self.assertRaises(ValidationError):
            self.entries.with_user(self.manager).create({"child_id": self.other.id, "room_id": self.room.id,
                                                         "kind": "note", "notes": "No attendance"})

    def test_t61_incident(self):
        with self.assertRaises(ValidationError):
            self.event("incident", 400, notes="Synthetic incident")
        row = self.event("incident", 400, notes="Synthetic incident", action_taken="Staff informed")
        self.assertEqual(row.create_uid.id, self.carer.id)
        with self.assertRaises(AccessError):
            self.event("note", 15, child_id=self.other.id, notes="Unassigned")
        with self.assertRaises(AccessError):
            row.with_user(self.users["reception"]).read(["notes"])
        self.child.write({"caregiver_ids": [Command.clear()]})
        self.assertFalse(self.entries.search([]))

    def test_t62_history(self):
        row = self.event("note", 35, mood="Happy", notes="Original")
        with self.assertRaises(AccessError):
            row.write({"notes": "Overwrite"})
        with self.assertRaises(AccessError):
            row.action_correct()
        managed = row.with_user(self.manager)
        with self.assertRaises(AccessError):
            managed.unlink()
        action = managed.action_correct()
        form = Form(self.entries.with_user(self.manager).with_context(**action["context"]))
        form.notes = "Revised"
        form.reason = "Correct transcription"
        new = form.save()
        self.assertEqual(new.previous_id.notes, "Original")
        self.assertFalse(managed.current)
        self.assertEqual(self.entries.search([]).ids, [new.id])
        html, _ = self.env["ir.actions.report"].with_user(self.manager)._render_qweb_html(REPORT, row.ids)
        self.assertIn(b"Revised", html)
        self.assertNotIn(b"Original", html)

    def test_t63_summary(self):
        for minute, name in [(60, "Drawing"), (330, "Outdoor play")]:
            activity = self.env["daycare.activity.type"].create({"name": name, "centre_id": self.centre.id})
            self.event("activity", minute, activity_id=activity.id, mood="Happy")
        row = self.event("meal", 180, meal_id=self.meal.id, consumption="all")
        self.event("nap", 210, nap_end=START + timedelta(minutes=300))
        self.event("note", 360, notes="Shared toys with friends.")
        self.event("incident", 390, notes="Synthetic incident - stumbled during play.", action_taken="Staff checked and comforted child.")
        reports = self.env["ir.actions.report"].with_user(self.manager)
        html, _ = reports._render_qweb_html(REPORT, row.ids)
        for phrase in (b"Aarav Patel", b"29 Dec 2026", b"Lunch", b"12:00", b"90 minutes", b"Drawing",
                       b"Outdoor play", b"Staff checked", b"Shared toys"):
            self.assertIn(phrase, html)
        for phrase in (b"Private detail", b"peanut", b"Riya Patel"):
            self.assertNotIn(phrase, html)
        if os.getenv("DAYCARE_SAMPLE"):
            # The TransactionCase cursor cannot serve concurrent HTTP asset requests.
            # Keep the real renderer and inline report CSS, omit shared web bundles here only.
            with patch.object(type(self.env["ir.qweb"]), "_get_asset_nodes", return_value=[]):
                pdf, fmt = reports.with_context(force_report_rendering=True)._render_qweb_pdf(REPORT, row.ids)
            self.assertEqual(fmt, "pdf")
            self.assertTrue(pdf.startswith(b"%PDF"))
            Path(os.environ["DAYCARE_SAMPLE"]).write_bytes(pdf)
        self.assertFalse(self.env["ir.attachment"].search([("res_model", "=", "daycare.daily")]))

    def test_t89_daily(self):
        row = self.event("note", 55, notes="Restricted")
        for user in (self.carer, self.users["accountant"], self.users["reception"]):
            with self.assertRaises(AccessError):
                self.env["ir.actions.report"].with_user(user)._render_qweb_html(REPORT, row.ids)
        with self.assertRaises(AccessError):
            row.sudo().export_data(["notes"])
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.env["ir.attachment"].create({"name": "summary.pdf", "res_model": row._name, "res_id": row.id,
                                               "public": True, "raw": b"example"})
        self.centre.sudo().write({"user_ids": [Command.unlink(self.manager.id)]})
        with self.assertRaises(AccessError):
            self.env["ir.actions.report"].with_user(self.manager)._render_qweb_html(REPORT, row.ids)

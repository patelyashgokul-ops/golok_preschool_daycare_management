from datetime import timedelta
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form, TransactionCase, freeze_time

from .booking_fixture import booking_fixture
from .test_booking import START


@freeze_time("2026-12-29 03:30:00")
class TestPickup(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.users, cls.room, assignments = booking_fixture(cls.env, "pickup")
        cls.manager = cls.users["manager"]
        cls.reception = cls.users["reception"]
        cls.child = assignments[0].child_id
        cls.other = assignments[1].child_id
        cls.guardian = cls.child.guardian_ids.with_user(cls.manager)
        cls.guardian.write({"may_authorize": True})
        cls.booking = cls.env["daycare.booking"].with_user(cls.reception).create({
            "child_id": cls.child.id, "room_id": cls.room.id, "assignment_id": assignments[0].id,
            "start_at": START, "end_at": START + timedelta(hours=8)})
        cls.booking.with_user(cls.manager).action_confirm()
        with freeze_time(START):
            cls.booking.action_check_in()
        cls.visit = cls.booking.attendance_ids
        cls.auth = cls.env["daycare.pickup.authorization"].with_user(cls.reception)
        cls.wizards = cls.env["daycare.pickup"].with_user(cls.reception)
        cls.history = cls.env["daycare.handover"].with_user(cls.reception)
        cls.values = dict(child_id=cls.child.id, guardian_id=cls.guardian.id, name="Rohan Patel",
                          phone="0000000000", relationship="Uncle", evidence="Consent-29",
                          valid_from=START.date(), valid_until=START.date())

    def decide(self, record, decision="activate", reason="Guardian consent checked"):
        self.env["daycare.pickup.decision"].with_user(self.manager).create({
            "authorization_id": record.id, "decision": decision, "reason": reason}).action_apply()

    def approved(self, **values):
        record = self.auth.create(dict(self.values, **values))
        self.decide(record)
        return record

    def wizard(self, record, **values):
        return self.wizards.create(dict({"attendance_id": self.visit.id, "authorization_id": record.id,
                                         "verified": True, "method": "document"}, **values))

    def still_open(self):
        self.assertFalse(self.history.search([]))
        self.assertFalse(self.visit.departure)
        self.assertEqual((self.booking.state, self.booking.attendance_state), ("confirmed", "in_care"))

    def test_t48_demo(self):
        request = self.env["daycare.extra"].with_user(self.reception).create({
            "booking_id": self.booking.id, "reason": "Family request", "requested_end": START + timedelta(hours=9)})
        request.with_user(self.manager).action_approve()
        auth = self.approved()
        with freeze_time(START + timedelta(hours=9)):
            form = Form(self.wizards.with_context(default_attendance_id=self.visit.id))
            form.authorization_id = auth
            form.method = "document"
            form.verified = True
            form.save().action_handover()
            proof = self.history.search([])
            self.assertEqual((proof.person, proof.relationship, proof.guardian, proof.evidence),
                             ("Rohan Patel", "Uncle", "Priya Patel", "Consent-29"))
            self.assertEqual(proof.verified_at, START + timedelta(hours=9))
            self.assertEqual(proof.verified_at, self.visit.departure)
            self.assertEqual(self.visit.closed_by.id, self.reception.id)
            self.assertEqual(self.booking.actual_minutes, 540)
            self.assertEqual(self.visit.actual_minutes, 540)
            self.assertFalse(self.booking.late_pickup)
            self.assertEqual((self.booking.state, self.booking.attendance_state), ("completed", "completed"))
            self.assertEqual(self.room.present_now, 0)

    def test_t49_late(self):
        wizard = self.wizard(self.approved())
        with freeze_time(START + timedelta(hours=9)):
            wizard.action_handover()
            self.assertTrue(self.booking.late_pickup)
            self.assertFalse(self.env["daycare.charge"].search([("extra_id.booking_id", "=", self.booking.id)]))

    def test_t50_rollback(self):
        wizard = self.wizard(self.approved())
        with patch.object(type(self.booking), "_complete_visit", side_effect=ValidationError("Rollback")):
            with self.assertRaisesRegex(ValidationError, "Rollback"):
                wizard.action_handover()
        self.still_open()
        wizard.action_handover()
        with self.assertRaises(ValidationError):
            wizard.action_handover()
        self.assertEqual(self.history.search_count([]), 1)

    def test_t64_permission(self):
        with self.assertRaises(AccessError):
            self.guardian.with_user(self.reception).write({"may_authorize": True})
        with self.assertRaises(ValidationError):
            self.auth.create(dict(self.values, child_id=self.other.id))
        self.guardian.write({"may_authorize": False})
        with self.assertRaises(ValidationError):
            self.auth.create(self.values)
        self.still_open()

    def test_t65_decision(self):
        auth = self.auth.create(dict(self.values, state="active"))
        self.assertEqual(auth.state, "pending")
        with self.assertRaises(AccessError):
            auth.write({"state": "active"})
        with self.assertRaises(ValidationError):
            self.decide(auth, reason=" ")
        with self.assertRaises(ValidationError):
            self.wizard(auth).action_handover()
        self.decide(auth)
        self.assertEqual(auth.activated_by.id, self.manager.id)
        self.assertEqual(auth.activated_at, START)
        with self.assertRaises(AccessError):
            auth.with_user(self.manager).unlink()

    def test_t66_validity(self):
        wizard = self.wizard(self.approved())
        with freeze_time("2026-12-29 18:31:00"):
            with self.assertRaises(ValidationError):
                wizard.action_handover()
        future = START.date() + timedelta(days=1)
        with self.assertRaises(ValidationError):
            self.wizard(self.approved(valid_from=future, valid_until=future)).action_handover()
        self.still_open()

    def test_t67_wrong_child(self):
        guardian = self.other.guardian_ids.with_user(self.manager)
        guardian.write({"may_authorize": True})
        other = self.approved(child_id=self.other.id, guardian_id=guardian.id)
        wizard = self.wizard(other)
        self.assertFalse(wizard.available_ids)
        with self.assertRaises(ValidationError):
            wizard.action_handover()
        self.still_open()

    def test_t68_verification(self):
        auth = self.approved()
        form = Form(self.wizards.with_context(default_attendance_id=self.visit.id))
        form.verified = True
        with self.assertRaises(AssertionError):
            form.save()
        form.authorization_id = auth
        with self.assertRaises(AssertionError):
            form.save()
        for vals in ({"verified": False}, {"method": "photo"}):
            with self.assertRaises(ValidationError):
                self.wizard(auth, **vals).action_handover()
        with self.assertRaises(AccessError):
            self.wizard(auth).with_user(self.manager).action_handover()
        self.guardian.write({"may_authorize": False})
        with self.assertRaises(ValidationError):
            self.wizard(auth).action_handover()
        self.still_open()

    def test_t69_scope(self):
        auth = self.approved()
        wizard = self.wizard(auth)
        others, room, assignments = booking_fixture(self.env, "remote")
        child = assignments[0].child_id
        child.guardian_ids.with_user(others["manager"]).write({"may_authorize": True})
        foreign = self.auth.with_user(others["reception"]).create(dict(
            self.values, child_id=child.id, guardian_id=child.guardian_ids.id))
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self.wizard(foreign)
        with self.assertRaises(AccessError):
            self.wizards.new({"authorization_id": foreign.id}).phone
        for role in ("caregiver", "accountant"):
            with self.assertRaises(AccessError):
                auth.with_user(self.users[role]).read(["phone"])
        with self.assertRaises(AccessError):
            auth.sudo().export_data(["phone"])
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.env["ir.attachment"].create({"name": "private", "res_model": auth._name, "res_id": auth.id,
                                               "public": True, "raw": b"example"})
        self.room.centre_id.sudo().write({"user_ids": [Command.unlink(self.reception.id)]})
        with self.assertRaises(AccessError):
            wizard.action_handover()
        self.assertFalse(self.visit.sudo().departure)

    def test_t70_history(self):
        auth = self.approved()
        self.wizard(auth).action_handover()
        proof = self.history.search([])
        self.decide(auth, "revoke", "Permission withdrawn")
        self.guardian.partner_id.sudo().write({"name": "Updated name"})
        self.assertEqual(proof.guardian, "Priya Patel")
        for record in (proof, auth):
            with self.assertRaises(AccessError):
                record.unlink()
        with self.assertRaises(AccessError):
            proof.with_user(self.manager).write({"person": "Override"})
        values = {"handover_id": proof.id, "reason": "Clerical note", "correction": "Additional context"}
        notes = self.env["daycare.handover.correction"]
        with self.assertRaises(AccessError):
            notes.with_user(self.reception).create(values)
        note = notes.with_user(self.manager).create(values)
        self.assertEqual(note.create_uid.id, self.manager.id)
        with self.assertRaises(AccessError):
            note.unlink()

    def test_t93_revoked(self):
        auth = self.approved()
        wizard = self.wizard(auth)
        self.assertIn(auth, wizard.available_ids)
        self.decide(auth, "revoke", "Consent withdrawn")
        self.assertEqual(auth.revoked_by.id, self.manager.id)
        with self.assertRaises(ValidationError):
            wizard.action_handover()
        self.still_open()

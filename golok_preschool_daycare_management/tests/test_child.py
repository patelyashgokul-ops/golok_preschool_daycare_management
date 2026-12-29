from datetime import date, timedelta

from dateutil.relativedelta import relativedelta
from psycopg2.errors import UniqueViolation

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, TransactionCase, new_test_user
from odoo.tools import mute_logger

from .test_configuration import MODULE


class TestDaycareChildren(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.users = {
            role: new_test_user(cls.env, login="children_" + role, groups=MODULE + ".group_" + role,
                                context={"no_reset_password": True},
                                company_id=cls.env.company.id, company_ids=[Command.set([cls.env.company.id])])
            for role in ("admin", "manager", "reception", "caregiver", "accountant")
        }
        cls.manager = cls.users["manager"]
        cls.reception = cls.users["reception"]
        cls.carer = cls.users["caregiver"]
        cls.centre = cls.env["daycare.centre"].create({
            "name": "Little Stars", "code": "CHILD", "user_ids": [Command.set([u.id for u in cls.users.values()])]})
        cls.other = cls.env["daycare.centre"].create({"name": "Other", "code": "OTHER"})
        cls.age = cls.env["daycare.age.group"].create({
            "name": "Preschool", "centre_id": cls.centre.id, "min_months": 36, "max_months": 60})
        cls.other_age = cls.env["daycare.age.group"].create({
            "name": "Other", "centre_id": cls.other.id, "max_months": 120})
        cls.priya, cls.rahul = cls.env["res.partner"].create([{"name": "Priya Patel"}, {"name": "Rahul Patel"}])
        cls.values = {"name": "Aarav Patel", "centre_id": cls.centre.id, "age_group_id": cls.age.id,
                      "birth_date": date(2022, 2, 7), "admission_date": date(2026, 12, 29)}
        cls.children = cls.env["daycare.child"]
        cls.aarav = cls.children.with_user(cls.reception).create(cls.values)
        cls.managed = cls.aarav.with_user(cls.manager)
        cls.links = cls.env["daycare.guardian"].with_user(cls.reception)

    def link(self, partner, primary=False):
        return self.links.create({"child_id": self.aarav.id, "partner_id": partner.id,
                                  "relationship": "Parent", "is_primary": primary, "emergency": True})

    def activate(self):
        self.link(self.priya, True)
        self.aarav.write({"billing_partner_id": self.priya.id})
        self.managed.write({"caregiver_ids": [Command.link(self.carer.id)]})
        self.managed.action_activate()

    def care(self, model="daycare.allergy"):
        return self.env[model].with_user(self.manager).create({
            "child_id": self.aarav.id, "instruction": "Avoid peanuts", "notes": "Reported by guardian"})

    def test_t06_registration(self):
        self.assertEqual(self.aarav.state, "draft")
        self.assertTrue(self.aarav.registration.startswith("CH/"))
        second = self.children.with_user(self.reception).create(dict(self.values, registration=self.aarav.registration))
        self.assertNotEqual(second.registration, self.aarav.registration)
        self.assertEqual(self.aarav.company_id.id, self.env.company.id)
        with self.assertRaises(AccessError):
            self.aarav.write({"registration": "FAKE"})

    def test_t07_age(self):
        expected = relativedelta(fields.Date.context_today(self.aarav), self.values["birth_date"]).years
        self.assertEqual(self.aarav.age, expected)
        with self.assertRaises(ValidationError):
            self.aarav.write({"birth_date": fields.Date.today() + timedelta(days=1)})
        with self.assertRaises(ValidationError):
            self.aarav.write({"admission_date": date(2020, 2, 2)})

    def test_t08_guardians(self):
        first = self.link(self.priya, True)
        self.assertTrue(first.emergency)
        with mute_logger("odoo.sql_db"), self.assertRaises((ValidationError, UniqueViolation)):
            self.link(self.priya)
        with mute_logger("odoo.sql_db"), self.assertRaises((ValidationError, UniqueViolation)):
            self.link(self.rahul, True)
        self.assertEqual(len(self.aarav.guardian_ids), 1)

    def test_t09_activation_rejected(self):
        with self.assertRaises(ValidationError):
            self.managed.action_activate()
        self.link(self.priya, True)
        with self.assertRaises(ValidationError):
            self.managed.action_activate()
        self.aarav.write({"billing_partner_id": self.rahul.id})
        with self.assertRaises(ValidationError):
            self.managed.action_activate()
        self.assertEqual(self.aarav.state, "draft")

    def test_t10_activation(self):
        primary = self.link(self.priya, True)
        second = self.link(self.rahul)
        self.aarav.write({"billing_partner_id": self.rahul.id})
        self.managed.action_activate()
        self.assertEqual(self.aarav.state, "active")
        self.assertEqual(self.aarav.billing_partner_id.id, self.rahul.id)
        self.assertNotEqual(primary.partner_id.id, self.rahul.id)
        with self.assertRaises(ValidationError):
            primary.with_user(self.manager).action_archive()
        with self.assertRaises(AccessError):
            primary.write({"emergency": False})
        with self.assertRaises(AccessError):
            second.action_make_primary()
        second.with_user(self.manager).action_make_primary()
        self.assertTrue(second.is_primary)
        self.assertFalse(primary.is_primary)

    def test_t11_reception_scope(self):
        with self.assertRaises(AccessError):
            self.aarav.action_activate()
        with self.assertRaises(AccessError):
            self.aarav.write({"state": "active"})
        with self.assertRaises(AccessError):
            self.aarav.create(dict(self.values, state="active"))
        with self.assertRaises(AccessError):
            self.aarav.action_archive()
        with self.assertRaises(AccessError):
            self.aarav.write({"caregiver_ids": [Command.link(self.carer.id)]})
        self.activate()
        with self.assertRaises(AccessError):
            self.aarav.write({"name": "Changed"})

    def test_t12_siblings(self):
        sibling = self.aarav.create(dict(self.values, name="Riya Patel", sibling_id=self.aarav.id))
        self.assertIn(sibling, self.aarav.sibling_ids)
        with self.assertRaises(ValidationError):
            self.aarav.write({"sibling_id": self.aarav.id})
        other = self.children.create(dict(self.values, centre_id=self.other.id, age_group_id=self.other_age.id))
        with self.assertRaises(ValidationError):
            self.aarav.sudo().write({"sibling_id": other.id})

    def test_t13_company_centre(self):
        with self.assertRaises(ValidationError):
            self.aarav.sudo().write({"age_group_id": self.other_age.id})
        other = self.children.create(dict(self.values, centre_id=self.other.id, age_group_id=self.other_age.id))
        with self.assertRaises(AccessError):
            other.with_user(self.manager).read(["name"])
        company = self.env["res.company"].create({"name": "External"})
        contact = self.env["res.partner"].create({"name": "External Contact", "company_id": company.id})
        with self.assertRaises(UserError):
            self.links.sudo().create({"child_id": self.aarav.id, "partner_id": contact.id, "relationship": "Parent"})
        with self.assertRaises(UserError):
            self.aarav.sudo().write({"billing_partner_id": contact.id})
        foreign = self.env["daycare.centre"].create({"name": "Foreign", "code": "DC", "company_id": company.id})
        age = self.env["daycare.age.group"].create({"name": "Age", "max_months": 60, "centre_id": foreign.id})
        child = self.children.create(dict(self.values, centre_id=foreign.id, age_group_id=age.id))
        with self.assertRaises(AccessError):
            child.with_user(self.users["admin"]).read(["name"])

    def test_t14_reception_warning(self):
        self.assertFalse(self.aarav.care_alert)
        allergy = self.care()
        self.assertTrue(self.aarav.care_alert)
        with self.assertRaises(AccessError):
            allergy.with_user(self.reception).read(["instruction"])
        with self.assertRaises(AccessError):
            self.aarav.read(["allergy_ids"])
        allergy.action_archive()
        self.assertFalse(self.aarav.care_alert)

    def test_t15_caregiver(self):
        self.activate()
        with self.assertRaises(ValidationError):
            self.managed.write({"caregiver_ids": [Command.link(self.reception.id)]})
        for model in ("daycare.allergy", "daycare.dietary", "daycare.health"):
            record = self.care(model).with_user(self.carer)
            self.assertEqual(record.read(["instruction"])[0]["instruction"], "Avoid peanuts")
            with self.assertRaises(AccessError):
                record.read(["notes"])
            with self.assertRaises(AccessError):
                record.write({"instruction": "Edit"})
        with self.assertRaises(AccessError):
            self.aarav.with_user(self.carer).read(["guardian_ids"])
        self.managed.write({"caregiver_ids": [Command.clear()]})
        with self.assertRaises(AccessError):
            record.read(["instruction"])
        with self.assertRaises(AccessError):
            self.aarav.with_user(self.carer).read(["name"])

    def test_t16_accountant(self):
        self.activate()
        for record in (self.aarav, self.care(), self.care("daycare.dietary"), self.care("daycare.health"),
                       self.aarav.guardian_ids, self.managed.history_ids):
            private = record.with_user(self.users["accountant"])
            with self.assertRaises(AccessError):
                private.read(["display_name"])
            with self.assertRaises(AccessError):
                private.search([])

    def test_t17_protected_files(self):
        self.aarav.write({"document": "c3ludGhldGlj"})
        self.assertTrue(self.managed.document)
        self.activate()
        with self.assertRaises(AccessError):
            self.aarav.with_user(self.carer).read(["photo", "document"])
        with self.assertRaises(AccessError):
            self.env["ir.binary"].with_user(self.carer)._get_stream_from(
                self.aarav.with_user(self.carer), "document")
        self.assertFalse(self.env["ir.attachment"].search([
            ("res_model", "=", "daycare.child"), ("res_id", "=", self.aarav.id), ("res_field", "=", "document")]))
        for record in (self.aarav, self.care()):
            with self.assertRaises(ValidationError):
                self.env["ir.attachment"].create({"name": "private", "raw": b"synthetic",
                                                  "res_model": record._name, "res_id": record.id, "public": True})

    def test_t18_exports(self):
        for record in (self.managed, self.care(), self.link(self.priya)):
            with self.assertRaises(AccessError):
                record.sudo().export_data(["display_name"])
            self.assertNotIn("message_ids", record._fields)

    def test_t19_history_archive(self):
        self.activate()
        self.care()
        self.managed.action_archive()
        self.assertFalse(self.aarav.active)
        self.assertFalse(self.aarav.with_user(self.carer).with_context(active_test=False).search([]))
        history = self.managed.history_ids
        self.assertTrue({"registered", "guardian", "activated", "care", "archived"} <= set(history.mapped("event")))
        self.assertEqual(history.filtered(lambda h: h.event == "activated").actor_id.id, self.manager.id)
        with self.assertRaises(AccessError):
            history.write({"event": "registered"})
        with self.assertRaises(AccessError):
            self.managed.unlink()
        self.managed.action_unarchive()
        self.assertTrue(self.aarav.active)

    def test_t20_form_and_search(self):
        form = Form(self.children.with_user(self.reception))
        form.name = "Riya Patel"
        form.centre_id = self.centre
        form.age_group_id = self.age
        form.birth_date = date(2022, 3, 1)
        with form.guardian_ids.new() as link:
            link.partner_id = self.priya
            link.relationship = "Parent"
            link.is_primary = True
        form.billing_partner_id = self.priya
        child = form.save()
        self.assertEqual(child.guardian_ids.partner_id.id, self.priya.id)
        self.assertTrue(child.registration.startswith("CH/"))
        with Form(self.aarav.with_user(self.reception)) as form:
            form.name = "Aarav Patel"
        self.assertIn(self.aarav, self.aarav.search([("registration", "=", self.aarav.registration)]))
        self.assertIn(self.aarav, self.aarav.search([("age_group_id", "=", self.age.id)]))
        for role in ("reception", "caregiver", "accountant"):
            menus = self.env["ir.ui.menu"].with_user(self.users[role])._visible_menu_ids()
            self.assertEqual(self.env.ref(MODULE + ".menu_health").id in menus, role == "caregiver")
            self.assertEqual(self.env.ref(MODULE + ".menu_child").id in menus, role != "accountant")

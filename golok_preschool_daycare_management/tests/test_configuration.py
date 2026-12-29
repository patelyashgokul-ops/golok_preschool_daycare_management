from psycopg2.errors import UniqueViolation

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase, new_test_user
from odoo.tools import mute_logger


MODULE = "golok_preschool_daycare_management"


class TestDaycareConfiguration(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.other = cls.env["res.company"].create({"name": "Other Daycare Company"})
        cls.users = {
            role: new_test_user(cls.env, login="dc_" + role, groups=MODULE + ".group_" + role,
                                context={"no_reset_password": True},
                                company_id=cls.company.id, company_ids=[Command.set([cls.company.id])])
            for role in ("admin", "manager", "reception", "caregiver", "accountant")
        }
        cls.centres = cls.env["daycare.centre"]
        cls.centre = cls.centres.create({
            "name": "Test Centre", "code": " dc ",
            "user_ids": [Command.set([u.id for u in cls.users.values()])],
        })
        cls.hidden = cls.centres.create({"name": "Unassigned", "code": "HID"})
        cls.foreign = cls.centres.create({"name": "Other Company", "code": "DC", "company_id": cls.other.id})
        cls.meals = cls.env["daycare.meal.type"]
        cls.meal = cls.meals.create({"name": "Snack", "centre_id": cls.centre.id})
        cls.hidden_meal = cls.meals.create({"name": "Hidden", "centre_id": cls.hidden.id})

    def test_t01_centre_identity(self):
        self.assertEqual(self.centre.code, "DC")
        self.assertEqual(self.centre.tz, "Asia/Kolkata")
        self.assertEqual(self.foreign.code, self.centre.code)
        with mute_logger("odoo.sql_db"), self.assertRaises((UniqueViolation, ValidationError)):
            self.centres.create({"name": "Duplicate", "code": "Dc"})
        with self.assertRaises(ValidationError):
            self.centre.write({"code": " "})

    def test_t02_schedule(self):
        for start, end in [(8, 8), (18, 2), (-1, 18), (9, 25)]:
            with self.assertRaises(ValidationError):
                self.centre.write({"opening_hour": start, "closing_hour": end})
        with self.assertRaises(ValidationError):
            self.centre.write(dict.fromkeys(["monday", "tuesday", "wednesday", "thursday", "friday"], False))
        holiday = self.env["daycare.holiday"].create({
            "name": "Closure", "date": "2026-12-30", "centre_id": self.centre.id})
        self.assertEqual(holiday.company_id, self.company)

    def test_t03_age_and_types(self):
        groups = self.env["daycare.age.group"]
        for low, high in [(-1, 5), (12, 12), (24, 12)]:
            with self.assertRaises(ValidationError):
                groups.create({"name": "Invalid", "centre_id": self.centre.id,
                               "min_months": low, "max_months": high})
        group = groups.create({"name": "Infant", "centre_id": self.centre.id, "max_months": 12})
        self.assertEqual(group.min_months, 0)
        activity = self.env["daycare.activity.type"].create({"name": "Art", "centre_id": self.centre.id})
        for master in (group, activity, self.meal):
            self.assertEqual(master.company_id, self.company)

    def test_t04_billing(self):
        self.assertEqual(self.centre.rounding, "30")
        self.centre.write({"rounding": "60", "billing_day": 28})
        self.assertEqual(self.centre.rounding, "60")
        with self.assertRaises(ValueError):
            self.centre.write({"rounding": "15"})
        with self.assertRaises(ValidationError):
            self.centre.write({"billing_day": 29})
        journal = self.env["account.journal"].create({
            "name": "Daycare Sales", "code": "DCS", "type": "sale", "company_id": self.company.id})
        self.centre.write({"journal_id": journal.id})
        with self.assertRaises(AccessError):
            self.hidden.with_user(self.users["admin"]).write({"journal_id": journal.id})
        with self.assertRaises(ValidationError):
            self.foreign.write({"journal_id": journal.id})

    def test_t05_sequences_and_archive(self):
        for code, prefix in [("daycare.child", "CH/"), ("daycare.booking", "BK/")]:
            self.assertTrue(self.env["ir.sequence"].next_by_code(code).startswith(prefix))
        admin = self.users["admin"]
        with self.assertRaises(AccessError):
            self.centre.with_user(admin).unlink()
        self.centre.with_user(admin).action_archive()
        self.assertFalse(self.centre.active)
        self.assertEqual(self.meal.centre_id, self.centre)
        with self.assertRaises(ValidationError):
            self.meals.create({"name": "Late", "centre_id": self.centre.id})

    def test_t85_admin_company(self):
        admin = self.users["admin"]
        centres = self.centres.with_user(admin)
        created = centres.create({"name": "New Centre", "code": "NEW"})
        created.write({"closing_hour": 19})
        self.assertIn(self.hidden.id, centres.search([]).ids)
        self.assertNotIn(self.foreign.id, centres.search([]).ids)
        with self.assertRaises(AccessError):
            self.foreign.with_user(admin).read(["name"])
        with self.assertRaises(AccessError):
            centres.create({"name": "Forbidden", "code": "NO", "company_id": self.other.id})
        with self.assertRaises(ValidationError):
            self.centre.with_user(admin).write({"company_id": self.other.id})
        with self.assertRaises(UserError):
            self.foreign.write({"user_ids": [Command.link(admin.id)]})
        with self.assertRaises(ValidationError):
            self.centre.write({"user_ids": [Command.link(self.env.ref("base.public_user").id)]})

    def test_t86_manager_scope(self):
        manager = self.users["manager"]
        meals = self.meals.with_user(manager)
        owned = meals.create({"name": "Tea", "centre_id": self.centre.id})
        owned.write({"name": "Afternoon Tea"})
        with self.assertRaises(AccessError):
            self.hidden_meal.with_user(manager).write({"name": "Invalid"})
        with self.assertRaises(AccessError):
            meals.create({"name": "Invalid", "centre_id": self.hidden.id})
        with self.assertRaises(ValidationError):
            owned.write({"centre_id": self.hidden.id})
        with self.assertRaises(AccessError):
            self.centre.with_user(manager).write({"user_ids": [Command.clear()]})
        self.centre.write({"user_ids": [Command.unlink(manager.id)]})
        self.assertFalse(meals.search([]))

    def test_t87_reception(self):
        user = self.users["reception"]
        centre = self.centre.with_user(user)
        self.assertEqual(centre.read(["name"])[0]["name"], "Test Centre")
        self.assertEqual(self.meals.with_user(user).search([]).ids, [self.meal.id])
        for field in ("user_ids", "billing_day", "journal_id"):
            with self.assertRaises(AccessError):
                centre.read([field])
        with self.assertRaises(AccessError):
            centre.action_archive()
        with self.assertRaises(AccessError):
            self.meal.with_user(user).write({"name": "Changed"})
        with self.assertRaises(AccessError):
            self.meals.with_user(user).create({"name": "Extra", "centre_id": centre.id})

    def test_t88_caregiver_scope_and_attachments(self):
        user = self.users["caregiver"]
        self.assertEqual(self.centres.with_user(user).search([]).ids, [self.centre.id])
        with self.assertRaises(AccessError):
            self.hidden_meal.with_user(user).read(["name"])
        with self.assertRaises(AccessError):
            self.meal.with_user(user).action_archive()
        with self.assertRaises(ValidationError):
            self.env["ir.attachment"].create({"name": "private.txt", "raw": b"synthetic",
                                             "res_model": self.centre._name, "res_id": self.centre.id})

    def test_t89_accountant(self):
        user = self.users["accountant"]
        self.assertFalse(user.has_group("account.group_account_invoice"))
        centre = self.centre.with_user(user)
        self.assertEqual(centre.read(["billing_day"])[0]["billing_day"], 1)
        self.assertEqual(centre.search([]).ids, [self.centre.id])
        with self.assertRaises(AccessError):
            centre.write({"billing_day": 2})
        with self.assertRaises(AccessError):
            self.meals.with_user(user).search([])
        menus = self.env["ir.ui.menu"].with_user(user)._visible_menu_ids()
        self.assertIn(self.env.ref(MODULE + ".menu_centre").id, menus)
        self.assertNotIn(self.env.ref(MODULE + ".menu_meal_type").id, menus)

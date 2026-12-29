from datetime import date

from psycopg2.errors import ExclusionViolation

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, TransactionCase, new_test_user
from odoo.tools import mute_logger

from .test_configuration import MODULE


class TestDaycarePlans(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.users = {
            role: new_test_user(cls.env, login="plan_" + role, groups=MODULE + ".group_" + role,
                                company_id=cls.env.company.id, company_ids=[Command.set([cls.env.company.id])],
                                context={"no_reset_password": True})
            for role in ("manager", "reception", "accountant", "caregiver")
        }
        cls.manager = cls.users["manager"]
        cls.centre = cls.env["daycare.centre"].create({
            "name": "Little Stars", "code": "PLAN", "user_ids": [Command.set([u.id for u in cls.users.values()])]})
        cls.other = cls.env["daycare.centre"].create({"name": "Other", "code": "PLAN2"})
        age = cls.env["daycare.age.group"].create({"name": "Preschool", "centre_id": cls.centre.id, "max_months": 60})
        cls.payer = cls.env["res.partner"].create({"name": "Priya Patel"})
        cls.child = cls.env["daycare.child"].with_user(cls.manager).create({
            "name": "Aarav Patel", "centre_id": cls.centre.id, "age_group_id": age.id,
            "birth_date": "2022-02-07", "admission_date": "2026-12-01",
            "billing_partner_id": cls.payer.id,
            "guardian_ids": [Command.create({"partner_id": cls.payer.id, "relationship": "Mother", "is_primary": True})],
        })
        cls.child.action_activate()
        cls.inr = cls.env.ref("base.INR")
        cls.inr.active = True
        cls.service = cls.env["product.product"].create({
            "name": "Daycare", "type": "service", "company_id": cls.env.company.id})
        cls.plans = cls.env["daycare.plan"].with_user(cls.manager)
        cls.assignments = cls.env["daycare.plan.assignment"].with_user(cls.manager)
        cls.terms = {"name": "Monthly Full Day", "kind": "monthly", "rate": 8000,
                     "centre_id": cls.centre.id, "currency_id": cls.inr.id, "product_id": cls.service.id,
                     "extra_rate": 150, "date_start": "2026-12-01"}
        cls.plan = cls.plans.create(cls.terms)

    def assign(self, plan=None, **kw):
        return self.assignments.create(dict({
            "child_id": self.child.id, "plan_id": (plan or self.plan).id,
            "date_start": "2026-12-01", "date_end": "2026-12-31",
        }, **kw))

    def test_t21_hourly(self):
        plan = self.plans.create(dict(self.terms, kind="hourly", rate=200))
        assignment = self.assign(plan)
        self.assertEqual(assignment.duration, 1)
        self.assertEqual(assignment._booking_base_amount(180), 600)
        self.assertEqual(assignment._booking_base_amount(181), 700)
        with self.assertRaises(ValidationError):
            assignment._booking_base_amount(0)

    def test_t22_half_day(self):
        plan = self.plans.create(dict(self.terms, kind="half_day", rate=350))
        assignment = self.assign(plan)
        self.assertEqual(assignment.duration, 4)
        self.assertEqual(assignment._booking_base_amount(240), 350)
        self.assertTrue(assignment._is_working_day(date(2026, 12, 29)))
        self.assertFalse(assignment._is_working_day(date(2026, 12, 27)))
        self.env["daycare.holiday"].create({
            "name": "Closure", "centre_id": self.centre.id, "date": "2026-12-29"})
        self.assertFalse(assignment._is_working_day(date(2026, 12, 29)))

    def test_t23_full_day(self):
        form = Form(self.plans)
        form.name = "Full Day"
        form.centre_id = self.centre
        form.kind = "full_day"
        form.currency_id = self.inr
        form.date_start = date(2026, 12, 1)
        form.product_id = self.service
        form.rate = 600
        form.extra_rate = 150
        assignment = self.assign(form.save())
        self.assertEqual(assignment.duration, 8)
        self.assertEqual(assignment._booking_base_amount(480), 600)
        self.assertEqual(assignment.extra_rate, 150)

    def test_t24_monthly(self):
        form = Form(self.assignments)
        form.child_id = self.child
        form.plan_id = self.plan
        form.date_start = date(2026, 12, 1)
        form.date_end = date(2026, 12, 31)
        assignment = form.save()
        self.assertEqual(assignment.billing_partner_id.id, self.payer.id)
        self.assertEqual(assignment.rate, 8000)
        self.assertEqual(assignment.duration, 8)
        self.assertEqual(assignment.currency_id.id, self.inr.id)
        self.assertEqual(sum(assignment._booking_base_amount(480) for _ in range(20)), 0)

    def test_t25_invalid_terms(self):
        for invalid in ({"rate": -1}, {"extra_rate": -1}, {"duration": 0}, {"date_end": "2026-11-30"}):
            with self.assertRaises(ValidationError):
                self.plan.write(invalid)
        foreign = self.env["res.company"].create({"name": "Foreign"})
        product = self.env["product.product"].create({
            "name": "Foreign Care", "company_id": foreign.id, "type": "service"})
        with self.assertRaises(UserError):
            self.plan.sudo().write({"product_id": product.id})
        goods = self.env["product.product"].create({"name": "Book", "type": "consu"})
        with self.assertRaises(ValidationError):
            self.plan.write({"product_id": goods.id})
        self.plan.write({"date_end": "2026-12-31"})
        for invalid in ({"date_start": "2026-11-30"}, {"date_end": "2026-11-30"},
                        {"date_end": "2027-01-01"}, {"date_end": False}, {"billing_partner_id": False}):
            with self.assertRaises(ValidationError):
                self.assign(**invalid)

    def test_t26_overlapping_assignments(self):
        first = self.assign(date_end=False)
        with mute_logger("odoo.sql_db"), self.assertRaises((ExclusionViolation, ValidationError)):
            self.assign()
        first.write({"date_end": "2026-12-15"})
        with mute_logger("odoo.sql_db"), self.assertRaises((ExclusionViolation, ValidationError)):
            self.assign(date_start="2026-12-15")
        second = self.assign(date_start="2026-12-16")
        self.assertTrue(second.active)
        second.action_archive()
        self.assign(date_start="2026-12-16")
        with mute_logger("odoo.sql_db"), self.assertRaises((ExclusionViolation, ValidationError)):
            second.action_unarchive()

    def test_t27_scope(self):
        assignment = self.assign()
        reception, accountant = self.users["reception"], self.users["accountant"]
        for user in (reception, accountant):
            self.assertEqual(self.plan.with_user(user).read(["rate"])[0]["rate"], 8000)
            self.assertEqual(assignment.with_user(user).read(["rate"])[0]["rate"], 8000)
            with self.assertRaises(AccessError):
                self.plan.with_user(user).write({"rate": 1})
            with self.assertRaises(AccessError):
                assignment.with_user(user).action_archive()
        with self.assertRaises(AccessError):
            assignment.with_user(accountant).read(["child_id"])
        self.assertEqual(assignment.with_user(accountant).billing_partner_id.id, self.payer.id)
        with self.assertRaises(AccessError):
            assignment.with_user(reception).read(["billing_partner_id"])
        with self.assertRaises(AccessError):
            self.plans.with_user(self.users["caregiver"]).search([])
        other = self.plans.sudo().create(dict(self.terms, centre_id=self.other.id))
        with self.assertRaises(AccessError):
            self.assign(other)
        with self.assertRaises(ValidationError):
            self.assignments.sudo().create({"child_id": self.child.id, "plan_id": other.id,
                                            "date_start": "2027-01-01"})
        self.centre.write({"user_ids": [Command.unlink(accountant.id)]})
        with self.assertRaises(AccessError):
            assignment.with_user(accountant).read(["rate"])

    def test_t78_price_snapshot(self):
        old = self.assign(rate=1, duration=2, rounding="60")
        self.plan.write({"rate": 9000, "extra_rate": 180, "duration": 9,
                         "rounding": "60", "currency_id": self.env.ref("base.USD").id})
        new = self.assign(date_start="2027-01-01", date_end=False)
        self.assertEqual(new.rate, 9000)
        self.assertEqual((old.rate, old.extra_rate, old.duration, old.rounding, old.currency_id.id),
                         (8000, 150, 8, "30", self.inr.id))
        for field in ("rate", "extra_rate", "duration", "currency_id", "rounding", "product_id", "child_id"):
            with self.assertRaises(AccessError):
                old.write({field: False})
        with self.assertRaises(AccessError):
            self.plan.unlink()
        self.plan.action_archive()
        self.assertEqual(old.rate, 8000)
        self.assertEqual(old._booking_base_amount(480), 0)
        with self.assertRaises(ValidationError):
            self.assign(date_start="2027-03-01", date_end=False)

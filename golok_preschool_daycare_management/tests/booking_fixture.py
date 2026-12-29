"""Synthetic records shared by transactional tests and the disposable race check."""
from odoo import Command
from odoo.tests import new_test_user


def booking_fixture(env, prefix):
    users = {role: new_test_user(
        env, login=prefix + role, groups="golok_preschool_daycare_management.group_" + role,
        company_id=env.company.id, company_ids=[Command.set([env.company.id])],
        context={"no_reset_password": True},
    ) for role in ("manager", "reception", "caregiver", "accountant")}
    centre = env["daycare.centre"].create({
        "name": "Little Stars", "code": prefix, "tz": "Asia/Kolkata",
        "user_ids": [Command.set([user.id for user in users.values()])],
    })
    age = env["daycare.age.group"].create({"name": "Preschool", "centre_id": centre.id, "max_months": 60})
    room = env["daycare.room"].with_user(users["manager"]).create({
        "name": "Sunshine Room", "code": "sun", "capacity": 2,
        "age_group_id": age.id, "centre_id": centre.id, "caregiver_id": users["caregiver"].id,
    })
    payer = env["res.partner"].create({"name": "Priya Patel"})
    product = env["product.product"].create({"name": "Daycare Service", "type": "service"})
    plan = env["daycare.plan"].create({
        "name": "Monthly Full Day", "kind": "monthly", "rate": 8000, "extra_rate": 150,
        "centre_id": centre.id, "product_id": product.id, "currency_id": env.ref("base.INR").id,
        "date_start": "2026-12-01",
    })
    assignments = []
    for name in ("Aarav Patel", "Riya Patel", "Mira Shah"):
        child = env["daycare.child"].create({
            "name": name, "centre_id": centre.id, "age_group_id": age.id,
            "birth_date": "2022-02-07", "admission_date": "2026-12-01",
            "billing_partner_id": payer.id,
            "guardian_ids": [Command.create({"partner_id": payer.id, "relationship": "Parent", "is_primary": True})],
        })
        child.action_activate()
        assignments.append(env["daycare.plan.assignment"].create({
            "child_id": child.id, "plan_id": plan.id, "date_start": "2026-12-01",
        }))
    return users, room, assignments

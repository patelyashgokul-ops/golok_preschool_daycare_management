import math

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError

from .child import FRONT, MANAGEMENT, PREFIX
from .configuration import WEEK


KINDS = [
    ("hourly", "Hourly"), ("half_day", "Half Day"),
    ("full_day", "Full Day"), ("monthly", "Monthly Full Day"),
]
DURATIONS = {"hourly": 1, "half_day": 4, "full_day": 8, "monthly": 8}
ROUNDING = [("30", "30 minutes"), ("60", "60 minutes")]
FINANCE = MANAGEMENT + "," + PREFIX + "accountant"


class CarePlan(models.Model):
    _name = "daycare.plan"
    _inherit = "daycare.centre.master"
    _description = "Care Plan"
    _check_company_auto = True

    kind = fields.Selection(KINDS, required=True, default="hourly", string="Plan Type")
    duration = fields.Float(string="Included Hours", required=True, default=1,
                            help="Hours per unit for hourly plans or hours per day for other plans.")
    currency_id = fields.Many2one("res.currency", required=True, ondelete="restrict",
                                  default=lambda self: self.env.company.currency_id)
    rate = fields.Monetary(string="Base Rate", required=True)
    extra_rate = fields.Monetary(string="Extra per Hour", required=True, default=0)
    product_id = fields.Many2one("product.product", string="Service Product", required=True,
                                 ondelete="restrict", check_company=True, groups=FINANCE)
    rounding = fields.Selection(ROUNDING, string="Rounding Interval", required=True, default="30")
    date_start = fields.Date(string="Effective From", required=True, default=fields.Date.context_today)
    date_end = fields.Date(string="Effective Through")
    tz = fields.Selection(related="centre_id.tz", string="Time Zone")
    opening_hour = fields.Float(related="centre_id.opening_hour")
    closing_hour = fields.Float(related="centre_id.closing_hour")
    working_days = fields.Char(compute="_compute_working_days")

    @api.depends("centre_id", *("centre_id." + day for day in WEEK))
    def _compute_working_days(self):
        for plan in self:
            plan.working_days = ", ".join(day.title() for day in WEEK if plan.centre_id[day])

    @api.onchange("kind")
    def _onchange_kind(self):
        self.duration = DURATIONS.get(self.kind, 1)

    @api.onchange("centre_id")
    def _onchange_centre(self):
        if self.centre_id:
            self.rounding = self.centre_id.rounding
            self.currency_id = self.centre_id.company_id.currency_id

    @api.model_create_multi
    def create(self, vals_list):
        prepared = []
        for vals in vals_list:
            values = dict(vals)
            centre = self.env["daycare.centre"].browse(vals.get("centre_id"))
            values.setdefault("duration", DURATIONS.get(vals.get("kind"), 1))
            if centre:
                centre.check_access("read")
                values.setdefault("rounding", centre.rounding)
                values.setdefault("currency_id", centre.company_id.currency_id.id)
            prepared.append(values)
        return super().create(prepared)

    @api.constrains("rate", "extra_rate", "kind", "duration", "date_start", "date_end")
    def _check_terms(self):
        for plan in self:
            if any(not math.isfinite(rate) or rate < 0 for rate in (plan.rate, plan.extra_rate)):
                raise ValidationError(_("Rates must be finite and non-negative."))
            if not 0 < plan.duration <= 24 or (plan.kind == "hourly" and plan.duration != 1):
                raise ValidationError(_("Use one hour for hourly plans and up to 24 hours for daily care."))
            if plan.date_end and plan.date_end < plan.date_start:
                raise ValidationError(_("The end date cannot precede the effective date."))

    @api.constrains("product_id", "company_id", "centre_id")
    def _check_product(self):
        for plan in self:
            product = plan.product_id
            product.check_access("read")
            if product.company_id and product.company_id != plan.company_id:
                raise ValidationError(_("The service product belongs to a different company."))
            if not product.active or not product.sale_ok or product.type != "service":
                raise ValidationError(_("Select an active service product available for sale."))


class PlanAssignment(models.Model):
    _name = "daycare.plan.assignment"
    _inherit = "daycare.private.record"
    _description = "Care Plan Assignment"
    _order = "date_start desc, id desc"
    _rec_name = "registration"
    _check_company_auto = True

    active = fields.Boolean(default=True)
    child_id = fields.Many2one("daycare.child", required=True, ondelete="restrict", index=True, groups=FRONT)
    registration = fields.Char(readonly=True, required=True, default="New", index=True)
    centre_id = fields.Many2one("daycare.centre", required=True, readonly=True, ondelete="restrict", index=True)
    company_id = fields.Many2one("res.company", required=True, readonly=True, ondelete="restrict", index=True)
    plan_id = fields.Many2one("daycare.plan", required=True, ondelete="restrict", check_company=True)
    billing_partner_id = fields.Many2one("res.partner", required=True, string="Billing Contact",
                                         ondelete="restrict", check_company=True, groups=FINANCE)
    date_start = fields.Date(required=True, string="Effective From", default=fields.Date.context_today)
    date_end = fields.Date(string="Effective Through", help="Inclusive. Leave empty for an open-ended assignment.")
    kind = fields.Selection(KINDS, readonly=True, required=True, string="Plan Type")
    duration = fields.Float(readonly=True, required=True, string="Included Hours")
    currency_id = fields.Many2one("res.currency", required=True, readonly=True, ondelete="restrict")
    rate = fields.Monetary(required=True, readonly=True, string="Agreed Base Rate")
    extra_rate = fields.Monetary(required=True, readonly=True, string="Extra per Hour")
    rounding = fields.Selection(ROUNDING, required=True, readonly=True, string="Rounding Interval")
    product_id = fields.Many2one("product.product", required=True, readonly=True, ondelete="restrict",
                                 check_company=True, groups=FINANCE, string="Service Product")

    # A singleton integer range represents the child without requiring btree_gist.
    # Both date boundaries are inclusive. NULL upper bounds are open-ended.
    _no_overlap = models.Constraint(
        """EXCLUDE USING gist (
            int8range(child_id::bigint, child_id::bigint, '[]') WITH &&,
            daterange(date_start, date_end, '[]') WITH &&
        ) WHERE (active)""",
        "A child cannot have overlapping primary care plans.",
    )

    @api.onchange("child_id")
    def _onchange_child(self):
        self.centre_id = self.child_id.centre_id
        self.company_id = self.child_id.company_id
        self.billing_partner_id = self.child_id.billing_partner_id
        self.plan_id = False

    @api.onchange("plan_id")
    def _onchange_plan(self):
        for key in ("kind", "duration", "currency_id", "rate", "extra_rate", "rounding", "product_id"):
            self[key] = self.plan_id[key]
        self.date_end = self.plan_id.date_end

    @api.model_create_multi
    def create(self, vals_list):
        self.check_access("create")
        prepared = []
        for vals in vals_list:
            child = self.env["daycare.child"].browse(vals.get("child_id")).exists()
            plan = self.env["daycare.plan"].browse(vals.get("plan_id")).exists()
            if not child or not plan:
                raise ValidationError(_("Choose a child and a care plan."))
            child.check_access("read")
            plan.check_access("read")
            if not child.active or child.state != "active" or not child.centre_id.active:
                raise ValidationError(_("Select an enrolled child at an active centre."))
            if not plan.active or plan.centre_id != child.centre_id:
                raise ValidationError(_("Choose an active plan at the child's centre."))
            plan._check_product()
            payer = child.billing_partner_id
            if not payer or not payer.active or vals.get("billing_partner_id", payer.id) != payer.id:
                raise ValidationError(_("Use the child's current billing contact."))
            start = fields.Date.to_date(vals.get("date_start", fields.Date.context_today(self)))
            end = fields.Date.to_date(vals.get("date_end", plan.date_end))
            if not start or start < max(child.admission_date, plan.date_start) or (end and end < start):
                raise ValidationError(_("Check the assignment dates against admission and plan validity."))
            if plan.date_end and (not end or end > plan.date_end):
                raise ValidationError(_("The assignment must end within the plan's validity period."))
            # Never accept caller-supplied snapshot values, including context defaults.
            prepared.append({
                "active": True, "child_id": child.id, "centre_id": child.centre_id.id,
                "company_id": child.company_id.id, "registration": child.registration,
                "plan_id": plan.id, "billing_partner_id": payer.id, "date_start": start, "date_end": end,
                "kind": plan.kind, "duration": plan.duration, "currency_id": plan.currency_id.id,
                "rate": plan.rate, "extra_rate": plan.extra_rate, "rounding": plan.rounding,
                "product_id": plan.product_id.id,
            })
        return super().create(prepared)

    def write(self, vals):
        self.check_access("write")
        if vals.keys() - {"date_end", "active"}:
            raise AccessError(_("Agreed terms are locked. End this assignment and create another."))
        for assignment in self:
            if "date_end" in vals:
                end = fields.Date.to_date(vals["date_end"])
                if not end or end < assignment.date_start or (assignment.date_end and end > assignment.date_end):
                    raise ValidationError(_("Only shorten the assignment within its original dates."))
            if vals.get("active") and not assignment.active:
                child = assignment.child_id
                if (not child.active or not child.centre_id.active or not assignment.plan_id.active
                        or child.billing_partner_id != assignment.billing_partner_id):
                    raise ValidationError(_("Check the child, plan and payer before restoring the assignment."))
        result = super().write(vals)
        # Apply the range change before a replacement is inserted in this transaction.
        self.flush_recordset(["active", "date_end"])
        return result

    def _is_working_day(self, day):
        """Resolve a centre-local date against live weekday and holiday settings."""
        self.ensure_one()
        centre = self.centre_id
        return bool(self.active and centre.active and self.date_start <= day
                    and (not self.date_end or day <= self.date_end)
                    and centre[WEEK[day.weekday()]]
                    and not self.env["daycare.holiday"].with_context(active_test=True).search_count(
                        [("centre_id", "=", centre.id), ("date", "=", day)], limit=1))

    def _booking_base_amount(self, minutes):
        """Quote the base portion only. Monthly care is billed per period."""
        self.ensure_one()
        if minutes <= 0 or not math.isfinite(minutes):
            raise ValidationError(_("Care duration must be positive."))
        if self.kind == "monthly":
            return 0.0
        if self.kind == "hourly":
            step = int(self.rounding)
            return self.currency_id.round(self.rate * math.ceil(minutes / step) * step / 60)
        return self.rate

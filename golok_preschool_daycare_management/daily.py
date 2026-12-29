from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError

from .booking import local_time, serialize_rows
from .child import MANAGEMENT


class Ingredient(models.Model):
    _name = "daycare.ingredient"
    _inherit = "daycare.centre.master"
    _description = "Ingredient"

    _unique = models.Constraint("UNIQUE(centre_id,name)", "This ingredient already exists.")


class Meal(models.Model):
    _name = "daycare.meal"
    _inherit = "daycare.private.record"
    _description = "Room Meal Plan"
    _rec_name = "menu"
    _order = "serve_at desc"

    room_id = fields.Many2one("daycare.room", required=True, ondelete="restrict")
    centre_id = fields.Many2one(related="room_id.centre_id", store=True)
    company_id = fields.Many2one(related="room_id.company_id", store=True)
    meal_type_id = fields.Many2one("daycare.meal.type", required=True, ondelete="restrict")
    menu = fields.Char(required=True)
    ingredient_ids = fields.Many2many("daycare.ingredient", string="Known Ingredients")
    incomplete = fields.Boolean(string="Some Ingredients Unknown", default=True)
    serve_at = fields.Datetime(required=True, string="Serving Time")
    care_date = fields.Date(compute="_compute_day", store=True, string="Centre Date")
    _unique = models.Constraint("UNIQUE(room_id,care_date,meal_type_id)", "Meal already planned for this room and day.")

    @api.depends("room_id", "serve_at")
    def _compute_day(self):
        for meal in self:
            meal.care_date = local_time(meal.serve_at, meal.room_id.centre_id).date() if meal.serve_at and meal.room_id else False

    def _validate_plan(self):
        self.ensure_one()
        self.room_id.check_access("read")
        centre = self.room_id.centre_id
        if not centre.active or not self.room_id.active or not self.menu.strip():
            raise ValidationError(_("Choose an active room and enter a menu."))
        for records in (self.meal_type_id, self.ingredient_ids.with_context(active_test=False)):
            records.check_access("read")
            if any(not r.active or r.centre_id != centre for r in records):
                raise ValidationError(_("Choose active meal types and ingredients from this centre."))
        if not self.ingredient_ids and not self.incomplete:
            raise ValidationError(_("List the ingredients or mark unknown ingredients for review."))

    @api.model_create_multi
    def create(self, vals_list):
        with self.env.cr.savepoint():
            meals = super().create(vals_list)
            for meal in meals:
                meal._validate_plan()
            return meals

    def write(self, vals):
        self.check_access("write")
        serialize_rows(self)
        if "room_id" in vals or self.env["daycare.daily"].sudo().search_count([("meal_id", "in", self.ids)]):
            raise ValidationError(_("The room is fixed and served plans must be retained."))
        with self.env.cr.savepoint():
            result = super().write(vals)
            for meal in self:
                meal._validate_plan()
            return result


KINDS = [("meal", "Meal"), ("activity", "Activity"), ("nap", "Nap"),
         ("note", "Care Note"), ("incident", "Incident")]
CONSUMPTION = [("all", "All"), ("some", "Some"), ("refused", "Refused"), ("withheld", "Not served")]


class Daily(models.Model):
    _name = "daycare.daily"
    _inherit = "daycare.private.record"
    _description = "Daily Care Entry"
    _rec_name = "kind"
    _order = "occurred_at desc, id desc"

    child_id = fields.Many2one("daycare.child", required=True, ondelete="restrict", index=True)
    centre_id = fields.Many2one(related="child_id.centre_id", store=True)
    company_id = fields.Many2one(related="child_id.company_id", store=True)
    room_id = fields.Many2one("daycare.room", required=True, ondelete="restrict")
    attendance_id = fields.Many2one("daycare.attendance", readonly=True, ondelete="restrict", groups=MANAGEMENT)
    care_date = fields.Date(readonly=True, index=True)
    kind = fields.Selection(KINDS, required=True)
    occurred_at = fields.Datetime(required=True, default=fields.Datetime.now, string="Event / Nap Start")
    nap_end = fields.Datetime()
    minutes = fields.Integer(compute="_compute_minutes")
    activity_id = fields.Many2one("daycare.activity.type", ondelete="restrict")
    meal_id = fields.Many2one("daycare.meal", ondelete="restrict")
    consumption = fields.Selection(CONSUMPTION)
    warning = fields.Text(compute="_compute_warning", exportable=False)
    mood = fields.Char()
    notes = fields.Text(exportable=False)
    action_taken = fields.Text(exportable=False)
    previous_id = fields.Many2one("daycare.daily", readonly=True, ondelete="restrict", copy=False)
    reason = fields.Char(string="Correction Reason", copy=False)
    current = fields.Boolean(default=True, readonly=True, copy=False)
    _one_revision = models.Constraint("UNIQUE(previous_id)", "This entry has already been corrected.")
    _one_meal = models.UniqueIndex("(child_id,meal_id) WHERE current", "Consumption already recorded.")
    _one_event = models.UniqueIndex("(child_id,kind,occurred_at) WHERE current", "Event already recorded.")

    @api.depends("nap_end", "occurred_at")
    def _compute_minutes(self):
        for row in self:
            row.minutes = int((row.nap_end - row.occurred_at).total_seconds() // 60) if row.nap_end and row.occurred_at else 0

    @api.depends("child_id", "meal_id", "meal_id.incomplete", "meal_id.ingredient_ids")
    @api.depends_context("uid")
    def _compute_warning(self):
        for row in self:
            lines = [_("Review ingredients and reported instructions before serving. Food safety is not verified.")]
            if row.child_id:
                row.child_id.check_access("read")
                for model, label in [("daycare.allergy", _("Reported allergy")), ("daycare.dietary", _("Dietary requirement"))]:
                    records = self.env[model].search([("child_id", "=", row.child_id.id), ("active", "=", True)])
                    lines.extend(f"{label}: {r.instruction}" for r in records)
            if row.meal_id:
                row.meal_id.check_access("read")
                lines.append(_("Ingredients: %s", ", ".join(row.meal_id.ingredient_ids.mapped("name")) or _("Unknown")))
            if not row.meal_id or row.meal_id.incomplete or not row.meal_id.ingredient_ids:
                lines.append(_("Unknown ingredients — review with staff before serving."))
            row.warning = "\n".join(lines)

    def _validate_event(self):
        self.ensure_one()
        child, room, start = self.child_id, self.room_id, self.occurred_at
        child.check_access("read")
        room.check_access("read")
        if child.centre_id != room.centre_id:
            raise ValidationError(_("Child and room must belong to the same centre."))
        day = local_time(start, child.centre_id).date()
        end = self.nap_end or start
        if end > fields.Datetime.now() or local_time(end, child.centre_id).date() != day:
            raise ValidationError(_("Record completed events within one centre day."))
        if (self.kind == "nap") != bool(self.nap_end) or (self.nap_end and self.minutes < 1):
            raise ValidationError(_("Only naps have an end, at least one minute after the start."))
        if (self.kind == "activity") != bool(self.activity_id):
            raise ValidationError(_("Select an activity type only for an activity."))
        if self.activity_id:
            self.activity_id.check_access("read")
            if self.activity_id.centre_id != child.centre_id or not self.activity_id.active:
                raise ValidationError(_("Select an active activity at this centre."))
        if self.kind == "incident":
            if not (self.action_taken or "").strip() or not (self.notes or "").strip():
                raise ValidationError(_("Describe the incident and staff response."))
        elif self.action_taken or (self.kind == "note" and not (self.notes or "").strip()):
            raise ValidationError(_("Enter care notes and reserve action taken for incidents."))
        if (self.kind == "meal") != bool(self.meal_id) or bool(self.meal_id) != bool(self.consumption):
            raise ValidationError(_("Select a plan and consumption status only for meals."))
        # Check both assignments first. Caregivers have no general attendance or booking access.
        visit = self.env["daycare.attendance"].sudo().search([
            ("child_id", "=", child.id), ("arrival", "<=", start),
            "|", ("departure", "=", False), ("departure", ">=", end)], limit=1)
        if not visit or visit.booking_id.care_date != day:
            raise ValidationError(_("The event must fall within checked-in attendance."))
        serialize_rows(visit.booking_id)
        transfers = self.env["daycare.booking.history"].sudo().search([
            ("booking_id", "=", visit.booking_id.id), ("segment_end", "!=", False)], order="segment_end,id")
        actual = visit.arrival_room_id
        for move in transfers:
            if move.segment_end <= start:
                actual = move.new_room_id
            elif move.segment_end < end:
                raise ValidationError(_("Split the nap at the room transfer."))
        if actual.id != room.id:
            raise ValidationError(_("Select the room occupied at that time."))
        if self.meal_id:
            meal = self.meal_id
            meal.check_access("read")
            serialize_rows(meal)
            if meal.room_id != room or meal.care_date != day or meal.serve_at > start or meal.serve_at < visit.arrival:
                raise ValidationError(_("Choose a served meal for this visit, room and date."))
        if self.nap_end and self.sudo().search_count([
                ("id", "!=", self.id), ("current", "=", True), ("child_id", "=", child.id),
                ("occurred_at", "<", end), ("nap_end", ">", start)]):
            raise ValidationError(_("Naps cannot overlap."))
        if self.previous_id and self.previous_id.attendance_id.id != visit.id:
            raise ValidationError(_("Corrections must stay within the same visit."))
        super(Daily, self.sudo()).write({"attendance_id": visit.id, "care_date": day})

    @api.model_create_multi
    def create(self, vals_list):
        result = self.browse()
        with self.env.cr.savepoint():
            for vals in vals_list:
                prior = self.browse(vals.get("previous_id"))
                if prior:
                    if not self._is_manager():
                        raise AccessError(_("Only management may correct a completed entry."))
                    prior.check_access("read")
                    serialize_rows(prior)
                    if not prior.current or not (vals.get("reason") or "").strip():
                        raise ValidationError(_("Correct the latest entry and give a reason."))
                    super(Daily, prior.sudo()).write({"current": False})
                    prior.flush_recordset(["current"])
                row = super().create([dict(vals, previous_id=prior.id, current=True, care_date=False)])
                if prior and (prior.child_id != row.child_id or prior.kind != row.kind):
                    raise ValidationError(_("Keep the original child and event type."))
                row._validate_event()
                result |= row
        return result

    def write(self, vals):
        raise AccessError(_("Entries are final. Ask a manager to record a correction."))

    def action_correct(self):
        self.ensure_one()
        self.check_access("read")
        if not self._is_manager() or not self.current:
            raise AccessError(_("Management can correct the latest entry only."))
        context = {"default_previous_id": self.id}
        for key in ("child_id", "room_id", "kind", "occurred_at", "nap_end", "activity_id",
                    "meal_id", "consumption", "notes", "mood", "action_taken"):
            value = self[key]
            context["default_" + key] = value.id if key.endswith("_id") else value
        return {"type": "ir.actions.act_window", "res_model": self._name, "view_mode": "form",
                "target": "new", "context": context}


class DailyReport(models.AbstractModel):
    _name = "report.golok_preschool_daycare_management.daily_summary"
    _description = "Daily Care Summary"

    def _get_report_values(self, docids, data=None):
        rows = self.env["daycare.daily"]
        if not rows._is_manager() or not docids or len(docids) != 1:
            raise AccessError(_("Management must select one entry for the child and date."))
        anchor = rows.browse(docids).exists()
        if not anchor:
            raise AccessError(_("Entry unavailable."))
        anchor.check_access("read")
        anchor.child_id.check_access("read")
        entries = rows.search([("child_id", "=", anchor.child_id.id), ("care_date", "=", anchor.care_date),
                               ("current", "=", True)], order="occurred_at,id")
        return {"docs": entries, "child": anchor.child_id, "day": anchor.care_date,
                "clock": lambda dt: local_time(dt, anchor.centre_id).strftime("%H:%M"),
                "kinds": dict(KINDS), "statuses": dict(CONSUMPTION)}

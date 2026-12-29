from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from odoo import fields, models, _
from odoo.exceptions import AccessError, ValidationError

from .booking import serialize_rows


OPERATIONS = [
    ("reschedule", "Reschedule"), ("transfer", "Transfer Room"),
    ("cancel", "Cancel Booking"), ("no_show", "Mark No-show"),
]


class BookingHistory(models.Model):
    _name = "daycare.booking.history"
    _inherit = "daycare.private.record"
    _description = "Booking Change History"
    _rec_name = "operation"
    _order = "create_date desc, id desc"

    booking_id = fields.Many2one("daycare.booking", required=True, ondelete="restrict", index=True)
    operation = fields.Selection(OPERATIONS, required=True)
    reason = fields.Text(required=True)
    actor_id = fields.Many2one("res.users", required=True, ondelete="restrict")
    old_room_id = fields.Many2one("daycare.room", required=True, ondelete="restrict", index=True)
    new_room_id = fields.Many2one("daycare.room", required=True, ondelete="restrict")
    old_start = fields.Datetime(required=True)
    old_end = fields.Datetime(required=True)
    new_start = fields.Datetime(required=True)
    new_end = fields.Datetime(required=True)
    segment_start = fields.Datetime(string="Previous Room From")
    segment_end = fields.Datetime(string="Previous Room Until", index=True)
    assignment_id = fields.Many2one("daycare.plan.assignment", required=True, ondelete="restrict")
    currency_id = fields.Many2one("res.currency", required=True, ondelete="restrict")
    rate = fields.Monetary(required=True)
    extra_rate = fields.Monetary(required=True)
    old_amount = fields.Monetary(required=True)
    new_amount = fields.Monetary(required=True)


class BookingChange(models.TransientModel):
    _name = "daycare.booking.change"
    _description = "Change Confirmed Booking"

    booking_id = fields.Many2one("daycare.booking", required=True, readonly=True, ondelete="cascade")
    operation = fields.Selection(OPERATIONS, required=True, default="reschedule")
    room_id = fields.Many2one("daycare.room", string="New Room")
    centre_id = fields.Many2one(related="booking_id.centre_id")
    start_at = fields.Datetime(string="New Start")
    end_at = fields.Datetime(string="New End")
    reason = fields.Text(required=True)

    def action_apply(self):
        self.ensure_one()
        self.check_access("write")
        self.booking_id._apply_change(self.operation, self.reason, self.room_id, self.start_at, self.end_at)
        return {"type": "ir.actions.act_window_close"}


def local_to_utc(day, hour, zone):
    minute = round(hour * 60)
    if not 0 <= minute < 1440 or abs(hour * 60 - minute) > 0.00001:
        raise ValidationError(_("Enter a whole minute within the centre day."))
    wall = datetime.combine(day, datetime.min.time()) + timedelta(minutes=minute)
    possible = set()
    for fold in (0, 1):
        utc = wall.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
        if utc.astimezone(zone).replace(tzinfo=None) == wall:
            possible.add(utc.replace(tzinfo=None))
    if len(possible) != 1:
        raise ValidationError(_("This local time is missing or ambiguous after a clock change."))
    return possible.pop()


class GenerateBookings(models.TransientModel):
    _name = "daycare.booking.generate"
    _description = "Generate Monthly Bookings"

    child_id = fields.Many2one("daycare.child", required=True)
    centre_id = fields.Many2one(related="child_id.centre_id")
    tz = fields.Selection(related="centre_id.tz", string="Centre Time Zone")
    assignment_id = fields.Many2one("daycare.plan.assignment", required=True, string="Monthly Assignment")
    plan_id = fields.Many2one(related="assignment_id.plan_id")
    room_id = fields.Many2one("daycare.room", required=True)
    date_start = fields.Date(required=True, string="From")
    date_end = fields.Date(required=True, string="Through")
    start_hour = fields.Float(required=True, default=9, string="Local Start")
    end_hour = fields.Float(required=True, default=17, string="Local End")
    summary = fields.Text(readonly=True)

    def action_generate(self):
        self.ensure_one()
        self.check_access("write")
        bookings = self.env["daycare.booking"]
        if not bookings._is_manager():
            raise AccessError(_("Only management may generate bookings."))
        child, assignment, room = self.child_id, self.assignment_id, self.room_id
        for record in (child, assignment, room):
            record.check_access("read")
        if (assignment.child_id != child or assignment.kind != "monthly" or not assignment.active
                or not child.active or child.state != "active" or not child.centre_id.active
                or room.centre_id != child.centre_id or not room.active or room.age_group_id != child.age_group_id):
            raise ValidationError(_("Choose an active child, matching monthly assignment and eligible room."))
        if (self.date_end < self.date_start or self.date_start < assignment.date_start
                or (assignment.date_end and self.date_end > assignment.date_end)
                or not 0 <= self.start_hour < self.end_hour < 24):
            raise ValidationError(_("Choose a valid period within the assignment and same-day local hours."))

        # Use the confirmation lock order for resources shared across generated days.
        for record in (child, assignment, room):
            serialize_rows(record)
        zone = ZoneInfo(child.centre_id.tz)
        existing = bookings.search([
            ("child_id", "=", child.id), "|",
            "&", ("generated_date", ">=", self.date_start), ("generated_date", "<=", self.date_end),
            "&", ("care_date", ">=", self.date_start), ("care_date", "<=", self.date_end),
        ])
        sources = set(existing.mapped("generated_date"))
        occupied = {b.care_date for b in existing if b.state != "cancelled"}
        created = skipped = closed = 0
        conflicts = []
        for offset in range((self.date_end - self.date_start).days + 1):
            day = self.date_start + timedelta(days=offset)
            if not assignment._is_working_day(day):
                closed += 1
                continue
            if day in sources or day in occupied:
                skipped += 1
                continue
            try:
                with self.env.cr.savepoint():
                    booking = bookings.create({
                        "child_id": child.id, "assignment_id": assignment.id, "room_id": room.id,
                        "start_at": local_to_utc(day, self.start_hour, zone),
                        "end_at": local_to_utc(day, self.end_hour, zone),
                    })
                    booking.action_confirm()
                    booking._mark_generated(day)
            except ValidationError as error:
                conflicts.append(f"{day}: {error}")
            else:
                created += 1
        self.summary = _("Confirmed %(created)s, already booked %(skipped)s, closed %(closed)s, conflicts %(conflicts)s.",
                         created=created, skipped=skipped, closed=closed, conflicts=len(conflicts))
        if conflicts:
            self.summary += "\n" + "\n".join(conflicts)
        return {"type": "ir.actions.act_window", "name": _("Monthly Booking Results"),
                "res_model": self._name, "res_id": self.id, "view_mode": "form", "target": "new"}

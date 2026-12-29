from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import SQL

from .child import FRONT, MANAGEMENT, PREFIX


def peak_occupancy(intervals):
    """Departures precede arrivals at the same instant for half-open stays."""
    events = [(instant, delta) for start, end in intervals if start < end
              for instant, delta in ((start, 1), (end, -1))]
    peak = current = 0
    for _, delta in sorted(events):
        current += delta
        peak = max(peak, current)
    return peak


def local_time(instant, centre):
    return instant.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(centre.tz))


def serialize_rows(records):
    # A plain FOR UPDATE would leave a waiting REPEATABLE READ transaction
    # with its old snapshot. Produce a new row version without changing data.
    records.flush_recordset()
    for key in sorted(set(records.ids)):
        records.env.cr.execute(SQL(
            "UPDATE %s SET write_date = write_date WHERE id = %s",
            SQL.identifier(records._table), key,
        ))


class Room(models.Model):
    _name = "daycare.room"
    _inherit = "daycare.centre.master"
    _description = "Daycare Room"
    _check_company_auto = True

    code = fields.Char(required=True, copy=False)
    capacity = fields.Integer(required=True, default=1)
    age_group_id = fields.Many2one("daycare.age.group", required=True, ondelete="restrict")
    caregiver_id = fields.Many2one("res.users", required=True, ondelete="restrict",
                                   check_company=True, string="Assigned Caregiver")
    available_now = fields.Integer(compute="_compute_load", string="Available Now")
    reserved_now = fields.Integer(compute="_compute_load", string="Reserved Now")
    present_now = fields.Integer(compute="_compute_load", string="In Care")
    conflict = fields.Boolean(compute="_compute_load", string="Capacity Conflict")

    _unique_code = models.Constraint("UNIQUE(centre_id, code)", "Room code must be unique per centre.")

    @api.model_create_multi
    def create(self, vals_list):
        return super().create([dict(v, code=(v.get("code") or "").strip().upper()) for v in vals_list])

    @api.constrains("capacity", "age_group_id", "caregiver_id", "centre_id", "code")
    def _check_room(self):
        for room in self:
            if not room.code or room.capacity <= 0:
                raise ValidationError(_("Enter a room code and a positive capacity."))
            room.age_group_id.check_access("read")
            if room.age_group_id.centre_id != room.centre_id or not room.age_group_id.active:
                raise ValidationError(_("Choose an active age group at this centre."))
            user = room.caregiver_id.sudo()
            if (not user.active or user not in room.centre_id.sudo().user_ids
                    or not user.has_group(PREFIX + "caregiver")):
                raise ValidationError(_("Choose an assigned caregiver at this centre."))

    def write(self, vals):
        self.check_access("write")
        if "code" in vals:
            vals = dict(vals, code=(vals["code"] or "").strip().upper())
        if {"capacity", "age_group_id", "active"} & vals.keys():
            serialize_rows(self)
            now = fields.Datetime.now()
            for room in self:
                stays = self.env["daycare.booking"]._room_intervals(room, now, datetime.max)
                if stays and (not vals.get("active", True)
                              or vals.get("age_group_id", room.age_group_id.id) != room.age_group_id.id):
                    raise ValidationError(_("Resolve current and future reservations before changing the room."))
                if "capacity" in vals and vals["capacity"] < peak_occupancy(stays):
                    raise ValidationError(_("Capacity cannot be lower than the reserved peak."))
        return super().write(vals)

    def _compute_load(self):
        now = fields.Datetime.now()
        for room in self:
            stays = self.env["daycare.booking"]._room_intervals(room, now, datetime.max) if room.id else []
            room.reserved_now = sum(start <= now < end for start, end in stays)
            room.available_now = max(0, room.capacity - room.reserved_now)
            room.present_now = len(self.env["daycare.booking"]._open_presence(room=room)) if room.id else 0
            room.conflict = peak_occupancy(stays) > room.capacity


class Booking(models.Model):
    _name = "daycare.booking"
    _inherit = "daycare.private.record"
    _description = "Daycare Booking"
    _order = "start_at desc, id desc"

    name = fields.Char(required=True, default="New", readonly=True, copy=False)
    state = fields.Selection([("draft", "Draft"), ("confirmed", "Confirmed"),
                              ("cancelled", "Cancelled"), ("no_show", "No-show"), ("completed", "Completed")],
                             default="draft", required=True, readonly=True, index=True, copy=False)
    child_id = fields.Many2one("daycare.child", required=True, ondelete="restrict", index=True)
    centre_id = fields.Many2one(related="child_id.centre_id", store=True, index=True)
    company_id = fields.Many2one(related="child_id.company_id", store=True, index=True)
    assignment_id = fields.Many2one("daycare.plan.assignment", required=True, ondelete="restrict",
                                    string="Plan Assignment", groups=FRONT, index=True)
    plan_id = fields.Many2one(related="assignment_id.plan_id", groups=FRONT)
    room_id = fields.Many2one("daycare.room", required=True, ondelete="restrict", index=True)
    start_at = fields.Datetime(required=True, index=True, string="Start")
    end_at = fields.Datetime(required=True, index=True, string="End")
    care_date = fields.Date(compute="_compute_times", store=True, index=True, string="Centre Date")
    minutes = fields.Integer(compute="_compute_times", store=True, string="Scheduled Minutes")
    tz = fields.Selection(related="centre_id.tz", string="Centre Time Zone")
    currency_id = fields.Many2one(related="assignment_id.currency_id", groups=FRONT)
    base_amount = fields.Monetary(compute="_compute_base", store=True, groups=FRONT, string="Booking Base")
    confirmed_by = fields.Many2one("res.users", readonly=True, copy=False)
    confirmed_at = fields.Datetime(readonly=True, copy=False)
    room_since = fields.Datetime(readonly=True, copy=False)
    generated_date = fields.Date(readonly=True, copy=False)
    change_ids = fields.One2many("daycare.booking.history", "booking_id", readonly=True, groups=MANAGEMENT)
    _daily_source = models.Constraint("UNIQUE(child_id, generated_date)", "This day was already generated.")

    _unique_name = models.Constraint("UNIQUE(name)", "Booking numbers must be unique.")
    _editable = frozenset({"child_id", "assignment_id", "room_id", "start_at", "end_at"})

    @api.depends("start_at", "end_at", "child_id.centre_id")
    def _compute_times(self):
        for booking in self:
            booking.care_date = (local_time(booking.start_at, booking.child_id.centre_id).date()
                                 if booking.start_at and booking.child_id else False)
            booking.minutes = (int((booking.end_at - booking.start_at).total_seconds() // 60)
                               if booking.end_at and booking.start_at else 0)

    @api.depends("minutes", "assignment_id")
    def _compute_base(self):
        for booking in self:
            booking.base_amount = (booking.assignment_id._booking_base_amount(booking.minutes)
                                   if booking.assignment_id and booking.minutes > 0 else 0)

    @api.onchange("child_id")
    def _onchange_child(self):
        self.assignment_id = self.room_id = False

    @api.model
    def default_get(self, field_names):
        defaults = super().default_get(field_names)
        return {key: value for key, value in defaults.items() if key in self._editable} | {
            key: value for key, value in (("state", "draft"), ("name", "New")) if key in field_names
        }

    @api.model_create_multi
    def create(self, vals_list):
        self.check_access("create")
        prepared = []
        for vals in vals_list:
            if vals.get("state", "draft") != "draft" or vals.keys() - self._editable - {"state", "name"}:
                raise AccessError(_("Only draft booking details may be supplied."))
            number = self.env["ir.sequence"].next_by_code("daycare.booking")
            if not number:
                raise ValidationError(_("Configure the daycare booking sequence."))
            prepared.append(dict(vals, name=number, state="draft", confirmed_by=False, confirmed_at=False))
        bookings = super().create(prepared)
        bookings._check_details()
        return bookings

    def write(self, vals):
        self.check_access("write")
        if vals.keys() - self._editable or any(b.state != "draft" for b in self):
            raise AccessError(_("Only draft schedules can be edited directly."))
        result = super().write(vals)
        self._check_details()
        return result

    def _check_details(self):
        for b in self:
            child, room, assignment = b.child_id, b.room_id, b.assignment_id
            for record in (child, room, assignment):
                record.check_access("read")
            if (assignment.child_id != child or room.centre_id != child.centre_id
                    or assignment.centre_id != child.centre_id or b.centre_id != child.centre_id
                    or b.company_id != child.company_id or room.company_id != child.company_id
                    or assignment.company_id != child.company_id):
                raise ValidationError(_("Child, room and assignment must belong together at one centre."))
            if room.age_group_id != child.age_group_id:
                raise ValidationError(_("Select a room matching the child's age group."))
            if (b.start_at >= b.end_at or b.start_at.second or b.end_at.second
                    or b.start_at.microsecond or b.end_at.microsecond):
                raise ValidationError(_("Use whole minutes and an end later than the start."))

    def _check_schedule(self):
        self.ensure_one()
        self._check_details()
        centre, child, assignment = self.centre_id, self.child_id, self.assignment_id
        if not (centre.active and child.active and child.state == "active"
                and self.room_id.active and child.age_group_id.active and assignment.active):
            raise ValidationError(_("The child, room, age group, centre and assignment must be active."))
        self.room_id._check_room()
        start, end = local_time(self.start_at, centre), local_time(self.end_at, centre)
        if start.date() != end.date() or start.date() < child.admission_date:
            raise ValidationError(_("Choose a single centre day on or after admission."))
        if not assignment._is_working_day(start.date()):
            raise ValidationError(_("The plan does not cover this date or the centre is closed."))
        if (start.hour * 60 + start.minute < round(centre.opening_hour * 60)
                or end.hour * 60 + end.minute > round(centre.closing_hour * 60)):
            raise ValidationError(_("The booking must fit within centre opening hours."))
        if assignment.kind != "hourly" and self.minutes > round(assignment.duration * 60):
            raise ValidationError(_("This exceeds the agreed daily hours. Request extra care separately."))

    @api.model
    def _open_presence(self, room=None, child=None):
        """Return occupancy only. Include overdue stays even outside the caller's role."""
        domain = [("departure", "=", False)]
        if room:
            domain.append(("room_id", "=", room.id))
        if child:
            domain.append(("child_id", "=", child.id))
        return [(visit.booking_id.id, visit.arrival, visit.booking_id.approved_end)
                for visit in self.env["daycare.attendance"].sudo().search(domain)]

    @api.model
    def _intervals(self, domain, start, end, presence, exclude_ids=(), *, by_room=False):
        # Aggregate across the whole resource even when the caller has narrower read rights.
        rows = self.sudo().search(domain + [
            ("state", "=", "confirmed"), ("id", "not in", list(exclude_ids)),
            ("attendance_state", "!=", "completed"),
            ("start_at", "<", end), ("approved_end", ">", start),
        ])
        spans = {b.id: ((b.room_since or b.start_at) if by_room else b.start_at, b.approved_end) for b in rows}
        completed = self.sudo().search(domain + [
            ("attendance_state", "=", "completed"), ("id", "not in", list(exclude_ids)),
            ("arrival", "<", end), ("departure", ">", start),
        ])
        for booking in completed:
            spans[booking.id] = (max(booking.arrival, booking.room_since or booking.arrival)
                                 if by_room else booking.arrival, booking.departure)
        now = fields.Datetime.now()
        for key, arrived, planned_end in presence:
            if key in exclude_ids:
                continue
            original = spans.get(key, (arrived, planned_end))
            since = self.sudo().browse(key).room_since if by_room else False
            spans[key] = (since or min(original[0], arrived),
                          datetime.max if planned_end <= now else max(original[1], planned_end))
        return [(max(left, start), min(right, end)) for left, right in spans.values()
                if left < right and left < end and right > start]

    @api.model
    def _room_intervals(self, room, start, end, exclude_ids=()):
        stays = self._intervals([("room_id", "=", room.id)], start, end,
                                self._open_presence(room=room), exclude_ids, by_room=True)
        past = self.env["daycare.booking.history"].sudo().search([
            ("old_room_id", "=", room.id), ("booking_id", "not in", list(exclude_ids)),
            ("segment_end", ">", start), ("segment_start", "<", end),
        ])
        return stays + [(max(start, h.segment_start), min(end, h.segment_end)) for h in past]

    def _lock_reservations(self, destination=None):
        # Always acquire rows by resource type, then ascending ID.
        rooms = self.room_id | destination if destination else self.room_id
        for records in (self, self.child_id, self.assignment_id, rooms):
            serialize_rows(records)

    def _check_availability(self, *, from_time=None, until=None):
        self.ensure_one()
        start, end = from_time or self.start_at, until or self.approved_end
        if self._intervals([("child_id", "=", self.child_id.id)], start, end,
                           self._open_presence(child=self.child_id), self.ids):
            raise ValidationError(_("This child already has care during the requested time."))
        stays = self._room_intervals(self.room_id, max(self.room_since or start, start), end, self.ids)
        if peak_occupancy(stays) >= self.room_id.capacity:
            raise ValidationError(_("This room is at capacity during the requested time."))

    def action_confirm(self):
        self.check_access("write")
        if not self._is_manager():
            raise AccessError(_("Only daycare management can confirm bookings."))
        if any(b.state != "draft" for b in self):
            raise ValidationError(_("Only drafts can be confirmed."))
        with self.env.cr.savepoint():
            self._lock_reservations()
            for booking in self:
                booking._check_schedule()
                booking._check_availability()
                super(Booking, booking).write({
                    "state": "confirmed", "confirmed_by": self.env.uid, "confirmed_at": fields.Datetime.now(),
                })
        return True

    def _change_blocked(self):
        return self.state != "confirmed" or self.attendance_state == "completed"

    def _apply_change(self, operation, reason, destination=None, start=None, end=None):
        self.ensure_one()
        self.check_access("write")
        if not self._is_manager():
            raise AccessError(_("Only management may change a confirmed booking."))
        if not reason or not reason.strip():
            raise ValidationError(_("Enter a reason for this change."))
        if operation == "transfer":
            if not destination or destination == self.room_id:
                raise ValidationError(_("Choose a different room."))
            destination.check_access("read")
        else:
            destination = None
        with self.env.cr.savepoint():
            self._lock_reservations(destination)
            if self._change_blocked():
                raise ValidationError(_("This booking can no longer be changed."))
            now = fields.Datetime.now()
            present = any(key == self.id for key, *_ in self._open_presence(child=self.child_id))
            previous = {
                "booking_id": self.id, "actor_id": self.env.uid, "reason": reason.strip(),
                "operation": operation, "old_room_id": self.room_id.id, "old_start": self.start_at,
                "old_end": self.end_at, "old_amount": self.base_amount,
                "assignment_id": self.assignment_id.id, "currency_id": self.currency_id.id,
                "rate": self.assignment_id.rate, "extra_rate": self.assignment_id.extra_rate,
            }
            if operation == "no_show":
                if now <= self.approved_end or present or self.room_since:
                    raise ValidationError(_("Only an unattended booking past its end can be marked no-show."))
                vals = {"state": "no_show"}
            elif operation == "transfer":
                if now >= self.approved_end and not present:
                    raise ValidationError(_("The reservation has ended."))
                since = self.room_since or self.arrival or self.start_at
                if now > since:
                    previous.update(segment_start=since, segment_end=now)
                vals = {"room_id": destination.id, "room_since": now if present or now >= self.start_at else False}
            elif operation in ("cancel", "reschedule"):
                if now >= self.start_at or present or self.room_since:
                    raise ValidationError(_("Only future, unattended bookings may be cancelled or rescheduled."))
                if operation == "cancel":
                    vals = {"state": "cancelled"}
                else:
                    if not start or not end or start <= now or (start, end) == (self.start_at, self.end_at):
                        raise ValidationError(_("Choose a different future schedule."))
                    vals = {"start_at": start, "end_at": end}
            else:
                raise ValidationError(_("Unknown booking change."))
            if operation != "transfer":
                self._retire_extras()
            super().write(vals)
            if operation in ("reschedule", "transfer"):
                self._check_schedule()
                if present:
                    self._check_availability(from_time=now, until=(
                        self.approved_end if now < self.approved_end else datetime.max))
                else:
                    self._check_availability()
                (self.room_id | self.env["daycare.room"].browse(previous["old_room_id"])).invalidate_recordset(
                    ["reserved_now", "present_now", "available_now", "conflict"])
            previous.update(new_room_id=self.room_id.id, new_start=self.start_at,
                            new_end=self.end_at, new_amount=self.base_amount)
            self.env["daycare.booking.history"].sudo().with_context({}).create(previous)

    def _complete_visit(self):
        self.ensure_one()
        if self.state != "confirmed" or not self.attendance_ids.departure:
            raise ValidationError(_("Complete verified handover first."))
        super().write({"state": "completed"})

    def _mark_generated(self, day):
        self.ensure_one()
        if self.state != "confirmed" or self.care_date != day or self.generated_date:
            raise ValidationError(_("Invalid generated booking date."))
        super().write({"generated_date": day})


class Child(models.Model):
    _inherit = "daycare.child"

    def write(self, vals):
        if not vals.get("active", True) or "age_group_id" in vals:
            self.check_access("write")
            serialize_rows(self)
            if self.env["daycare.attendance"].sudo().search_count([
                ("child_id", "in", self.ids), ("departure", "=", False),
            ], limit=1):
                raise ValidationError(_("This child is still in care. Complete verified handover first."))
            if self.env["daycare.booking"].sudo().search_count([
                ("child_id", "in", self.ids), ("state", "=", "confirmed"),
                ("attendance_state", "!=", "completed"),
                ("approved_end", ">", fields.Datetime.now()),
            ], limit=1):
                raise ValidationError(_("Resolve current and future bookings before archiving or changing age group."))
        return super().write(vals)


class Assignment(models.Model):
    _inherit = "daycare.plan.assignment"

    @api.depends("registration", "plan_id.name", "date_start", "date_end")
    def _compute_display_name(self):
        for assignment in self:
            period = str(assignment.date_start or "")
            if assignment.date_end:
                period += " - " + str(assignment.date_end)
            assignment.display_name = f"{assignment.registration} | {assignment.plan_id.name} | {period}"

    def write(self, vals):
        if not vals.get("active", True) or "date_end" in vals:
            self.check_access("write")
            serialize_rows(self)
            domain = [("assignment_id", "in", self.ids), ("state", "=", "confirmed"),
                      ("attendance_state", "!=", "completed"), "|", ("attendance_state", "=", "in_care"),
                      ("approved_end", ">", fields.Datetime.now())]
            if vals.get("active", True) and vals.get("date_end"):
                domain.append(("care_date", ">", vals["date_end"]))
            if self.env["daycare.booking"].sudo().search_count(domain, limit=1):
                raise ValidationError(_("The proposed change would leave a confirmed booking without coverage."))
        return super().write(vals)

from collections import defaultdict

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Domain

from .booking import local_time, serialize_rows
from .child import PREFIX


class Attendance(models.Model):
    _name = "daycare.attendance"
    _inherit = "daycare.private.record"
    _description = "Daycare Attendance"
    _rec_name = "booking_id"
    _order = "arrival desc, id desc"

    booking_id = fields.Many2one("daycare.booking", required=True, readonly=True, ondelete="restrict", index=True)
    child_id = fields.Many2one(related="booking_id.child_id", store=True, index=True)
    centre_id = fields.Many2one(related="booking_id.centre_id", store=True, index=True)
    company_id = fields.Many2one(related="booking_id.company_id", store=True, index=True)
    room_id = fields.Many2one(related="booking_id.room_id", store=True, index=True)
    arrival_room_id = fields.Many2one("daycare.room", required=True, readonly=True, ondelete="restrict")
    arrival = fields.Datetime(required=True, readonly=True)
    checked_in_by = fields.Many2one("res.users", required=True, readonly=True, ondelete="restrict")
    departure = fields.Datetime(readonly=True)
    closed_by = fields.Many2one("res.users", readonly=True, ondelete="restrict")
    actual_minutes = fields.Integer(compute="_compute_minutes", store=True)

    _unique_booking = models.Constraint("UNIQUE(booking_id)", "This booking already has attendance.")
    _one_open = models.UniqueIndex("(child_id) WHERE departure IS NULL",
                                   "This child already has open attendance.")
    _valid_times = models.Constraint(
        "CHECK ((departure IS NULL AND closed_by IS NULL) OR "
        "(departure IS NOT NULL AND closed_by IS NOT NULL AND departure >= arrival))",
        "Departure must follow arrival and identify the staff member.",
    )

    @api.depends("arrival", "departure")
    def _compute_minutes(self):
        for visit in self:
            visit.actual_minutes = int((visit.departure - visit.arrival).total_seconds() // 60) if visit.departure else 0

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError(_("Record attendance through Check In on a confirmed booking."))

    def write(self, vals):
        raise AccessError(_("Attendance cannot be edited directly."))

    @api.ondelete(at_uninstall=False)
    def _retain_visits(self):
        raise AccessError(_("Attendance history cannot be deleted."))

    @api.model
    def _record_arrival(self, booking, now):
        # Only action_check_in calls this after all permissions and row locks.
        model = self.sudo().with_context({})
        return super(Attendance, model).create({
            "booking_id": booking.id, "arrival_room_id": booking.room_id.id,
            "arrival": now, "checked_in_by": self.env.uid,
        })

    def _verify_handover(self, handover):
        return (isinstance(handover, models.BaseModel) and handover._name == "daycare.handover"
                and len(handover) == 1 and handover.attendance_id.id == self.id
                and handover.verified_by.id == self.env.uid and handover.method
                and handover.authorization_id._valid_for(self.child_id, handover.verified_at))

    def _close_for_handover(self, handover, timestamp=None):
        self.ensure_one()
        self.check_access("read")
        booking = self.booking_id
        booking.check_access("write")
        with self.env.cr.savepoint():
            booking._lock_reservations()
            serialize_rows(self)
            if self.departure:
                raise ValidationError(_("Attendance has already been closed."))
            if not self._verify_handover(handover):
                raise AccessError(_("No verified handover was provided."))
            now = timestamp or fields.Datetime.now()
            if now < self.arrival:
                raise ValidationError(_("Departure cannot precede arrival."))
            super(Attendance, self.sudo().with_context({})).write({"departure": now, "closed_by": self.env.uid})
            booking._complete_visit()
            booking._refresh_presence()


class Booking(models.Model):
    _inherit = "daycare.booking"

    attendance_ids = fields.One2many("daycare.attendance", "booking_id", string="Attendance Records",
                                    readonly=True, copy=False)
    attendance_state = fields.Selection(
        [("expected", "Expected"), ("in_care", "In Care"), ("completed", "Completed")],
        compute="_compute_visit", store=True, index=True, string="Attendance")
    arrival = fields.Datetime(compute="_compute_visit", store=True, string="Actual Arrival")
    checked_in_by = fields.Many2one("res.users", compute="_compute_visit", store=True)
    departure = fields.Datetime(compute="_compute_visit", store=True, string="Actual Departure")
    actual_minutes = fields.Integer(compute="_compute_visit", store=True, string="Actual Minutes")
    late_arrival = fields.Boolean(compute="_compute_visit", store=True)
    approved_end = fields.Datetime(compute="_compute_approved_end", store=True, string="Approved End")
    late_pickup = fields.Boolean(compute="_compute_late_pickup")
    centre_today = fields.Boolean(compute="_compute_centre_today", search="_search_centre_today")

    @api.depends("state", "start_at", "attendance_ids.arrival", "attendance_ids.departure",
                 "attendance_ids.checked_in_by", "attendance_ids.actual_minutes")
    def _compute_visit(self):
        for booking in self:
            visit = booking.attendance_ids
            booking.arrival = visit.arrival
            booking.checked_in_by = visit.checked_in_by
            booking.departure = visit.departure
            booking.actual_minutes = visit.actual_minutes or 0
            booking.late_arrival = bool(visit and visit.arrival > booking.start_at)
            booking.attendance_state = (
                "completed" if visit.departure else "in_care" if visit else
                "expected" if booking.state == "confirmed" else False
            )

    @api.depends("end_at")
    def _compute_approved_end(self):
        for booking in self:
            booking.approved_end = booking.end_at

    @api.depends("departure", "arrival", "approved_end")
    def _compute_late_pickup(self):
        now = fields.Datetime.now()
        for booking in self:
            booking.late_pickup = bool(booking.arrival and (booking.departure or now) > booking.approved_end)

    @api.depends("care_date", "centre_id.tz")
    def _compute_centre_today(self):
        now = fields.Datetime.now()
        for booking in self:
            booking.centre_today = bool(booking.centre_id and booking.care_date == local_time(now, booking.centre_id).date())

    @api.model
    def _search_centre_today(self, operator, value):
        if operator not in ("in", "not in"):
            return NotImplemented
        days = defaultdict(list)
        now = fields.Datetime.now()
        for centre in self.env["daycare.centre"].with_context(active_test=False).search([]):
            days[local_time(now, centre).date()].append(centre.id)
        today = Domain.OR(Domain("centre_id", "in", ids) & Domain("care_date", "=", day)
                          for day, ids in days.items())
        return today if operator == "in" else ~today

    def _refresh_presence(self):
        self.room_id.invalidate_recordset(["reserved_now", "present_now", "conflict"])
        self.invalidate_recordset(["late_pickup"])

    def action_check_in(self):
        self.ensure_one()
        self.check_access("write")
        if not (self.env.su or self.env.user.has_group(PREFIX + "reception")):
            raise AccessError(_("Check-in requires the Receptionist role."))
        with self.env.cr.savepoint():
            self._lock_reservations()
            now = fields.Datetime.now()
            if self.state != "confirmed" or self.attendance_ids:
                raise ValidationError(_("Only confirmed bookings without attendance can be checked in."))
            self._check_schedule()
            local = local_time(now, self.centre_id)
            if self.care_date != local.date() or now >= self.approved_end:
                raise ValidationError(_("Check in on the centre's booking date before the approved end."))
            if local.hour * 60 + local.minute < round(self.centre_id.opening_hour * 60):
                raise ValidationError(_("The centre is not open yet."))
            if self._open_presence(child=self.child_id):
                raise ValidationError(_("This child is already in care."))
            self._check_availability(from_time=now)
            self.env["daycare.attendance"]._record_arrival(self, now)
            self._refresh_presence()
        return True

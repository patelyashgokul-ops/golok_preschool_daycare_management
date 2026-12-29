from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError

from .booking import local_time, serialize_rows
from .child import MANAGEMENT, PREFIX


class Booking(models.Model):
    _inherit = "daycare.booking"

    extra_ids = fields.One2many("daycare.extra", "booking_id", string="Extra Care", readonly=True, copy=False)

    @api.depends("end_at", "extra_ids.state", "extra_ids.requested_end")
    def _compute_approved_end(self):
        for booking in self:
            approved = booking.extra_ids.filtered(lambda r: r.state == "approved")
            booking.approved_end = max(approved.mapped("requested_end"), default=booking.end_at)

    def _validate_extra_end(self, requested):
        self.ensure_one()
        if self.state != "confirmed" or self.attendance_state not in ("expected", "in_care"):
            raise ValidationError(_("Extra care requires a confirmed booking or an open visit."))
        if not requested or requested.second or requested.microsecond or requested <= self.approved_end:
            raise ValidationError(_("Choose a later end time in whole minutes."))
        now = fields.Datetime.now()
        if requested <= now or (now >= self.approved_end and self.attendance_state != "in_care"):
            raise ValidationError(_("An expired booking without an open visit cannot be extended."))
        end = local_time(requested, self.centre_id)
        if end.date() != self.care_date or end.hour * 60 + end.minute > round(self.centre_id.closing_hour * 60):
            raise ValidationError(_("Extra care must end on the same centre day by closing time."))

    def _retire_extras(self):
        # Keep the original approval and its source for audit, without billing a cancelled slot.
        requests = self.extra_ids.filtered(lambda r: r.state in ("pending", "approved"))
        if requests:
            charges = self.env["daycare.charge"].sudo().search([("extra_id", "in", requests.ids)])
            if any(charge.state in ("reserved", "billed") for charge in charges):
                raise ValidationError(_("Reserved or billed extra care requires a billing correction."))
            charges.write({"state": "void"})
            requests._set_decision({"state": "superseded"})


class ExtraCare(models.Model):
    _name = "daycare.extra"
    _inherit = "daycare.private.record"
    _description = "Extra Care Request"
    _order = "create_date desc, id desc"
    _rec_name = "booking_id"

    booking_id = fields.Many2one("daycare.booking", required=True, ondelete="restrict", index=True)
    centre_id = fields.Many2one(related="booking_id.centre_id", store=True, index=True)
    company_id = fields.Many2one(related="booking_id.company_id", store=True, index=True)
    child_id = fields.Many2one(related="booking_id.child_id")
    room_id = fields.Many2one(related="booking_id.room_id")
    reason = fields.Text(required=True)
    requested_end = fields.Datetime(required=True)
    original_end = fields.Datetime(required=True, readonly=True)
    previous_end = fields.Datetime(string="Previously Approved End", required=True, readonly=True)
    state = fields.Selection([
        ("pending", "Pending"), ("approved", "Approved"), ("rejected", "Rejected"),
        ("superseded", "Superseded"),
    ], required=True, default="pending", readonly=True, index=True)
    decision_by = fields.Many2one("res.users", readonly=True, ondelete="restrict")
    decision_at = fields.Datetime(readonly=True)
    currency_id = fields.Many2one(related="booking_id.assignment_id.currency_id")
    rate = fields.Monetary(related="booking_id.assignment_id.extra_rate", string="Unit Rate")
    rounding = fields.Selection(related="booking_id.assignment_id.rounding", string="Rounding")
    minutes = fields.Integer(readonly=True, string="Additional Minutes")
    billed_minutes = fields.Integer(readonly=True, string="New Chargeable Minutes")
    amount = fields.Monetary(readonly=True, string="Additional Charge")

    @api.onchange("booking_id")
    def _onchange_booking(self):
        self.original_end = self.booking_id.end_at
        self.previous_end = self.booking_id.approved_end

    @api.model_create_multi
    def create(self, vals_list):
        self.check_access("create")
        if not (self.env.su or self.env.user.has_group(PREFIX + "reception")):
            raise AccessError(_("Only reception may submit an extra care request."))
        prepared = []
        for vals in vals_list:
            if vals.keys() - {"booking_id", "requested_end", "reason"}:
                raise AccessError(_("Decisions and amounts are set by the approval service."))
            booking = self.env["daycare.booking"].browse(vals.get("booking_id")).exists()
            if not booking:
                raise ValidationError(_("Select a booking."))
            booking.check_access("read")
            requested = fields.Datetime.to_datetime(vals.get("requested_end"))
            reason = (vals.get("reason") or "").strip()
            if not reason:
                raise ValidationError(_("Enter a reason for the extension."))
            booking._validate_extra_end(requested)
            prepared.append({
                "booking_id": booking.id, "requested_end": requested, "reason": reason,
                "original_end": booking.end_at, "previous_end": booking.approved_end,
                "state": "pending", "decision_at": False, "decision_by": False,
                "minutes": 0, "billed_minutes": 0, "amount": 0,
            })
        return super(ExtraCare, self.with_context({k: v for k, v in self.env.context.items()
                                                  if not k.startswith("default_")})).create(prepared)

    def write(self, vals):
        raise AccessError(_("Submitted extra care requests cannot be edited."))

    def _set_decision(self, values):
        return super(ExtraCare, self.sudo().with_context({})).write(values)

    def _increment(self):
        self.ensure_one()
        step = int(self.rounding)
        before = int((self.previous_end - self.original_end).total_seconds() // 60)
        after = int((self.requested_end - self.original_end).total_seconds() // 60)
        prior = ((before + step - 1) // step) * step
        total = ((after + step - 1) // step) * step
        # Difference of currency-rounded totals also handles fractional hourly prices.
        amount = self.currency_id.round(self.currency_id.round(total * self.rate / 60)
                                        - self.currency_id.round(prior * self.rate / 60))
        return after - before, total - prior, amount

    def _decide(self, approve):
        self.ensure_one()
        self.check_access("read")
        if not self._is_manager():
            raise AccessError(_("Only daycare management may decide extra care requests."))
        booking = self.booking_id
        booking.check_access("write")
        with self.env.cr.savepoint():
            booking._lock_reservations()
            serialize_rows(self)
            if self.state != "pending":
                raise ValidationError(_("This request is no longer pending."))
            values = {"decision_by": self.env.uid, "decision_at": fields.Datetime.now(),
                      "state": "approved" if approve else "rejected"}
            if approve:
                if self.original_end != booking.end_at or self.previous_end != booking.approved_end:
                    raise ValidationError(_("The schedule has changed. Request the remaining time again."))
                booking._validate_extra_end(self.requested_end)
                booking._check_schedule()
                booking._check_availability(from_time=self.previous_end, until=self.requested_end)
                minutes, chargeable, amount = self._increment()
                values.update(minutes=minutes, billed_minutes=chargeable, amount=amount)
            self._set_decision(values)
            if approve:
                self.env["daycare.charge"]._record_extra(self)
                booking._refresh_presence()
        return True

    def action_approve(self):
        return self._decide(True)

    def action_reject(self):
        return self._decide(False)


class Charge(models.Model):
    _name = "daycare.charge"
    _inherit = "daycare.private.record"
    _description = "Daycare Charge"
    _order = "service_date desc, id desc"
    _rec_name = "source_key"

    source_key = fields.Char(required=True, readonly=True, index=True)
    extra_id = fields.Many2one("daycare.extra", readonly=True, ondelete="restrict", groups=MANAGEMENT)
    centre_id = fields.Many2one("daycare.centre", required=True, readonly=True, ondelete="restrict", index=True)
    company_id = fields.Many2one("res.company", required=True, readonly=True, ondelete="restrict", index=True)
    registration = fields.Char(required=True, readonly=True)
    billing_partner_id = fields.Many2one("res.partner", required=True, readonly=True, ondelete="restrict")
    service_date = fields.Date(required=True, readonly=True)
    currency_id = fields.Many2one("res.currency", required=True, readonly=True, ondelete="restrict")
    rate = fields.Monetary(required=True, readonly=True, string="Unit Rate")
    billed_minutes = fields.Integer(required=True, readonly=True, string="Chargeable Minutes")
    amount = fields.Monetary(required=True, readonly=True)
    state = fields.Selection([
        ("unbilled", "Unbilled"), ("reserved", "Reserved"), ("billed", "Billed"), ("zero", "No Charge"), ("void", "Void"),
    ], required=True, readonly=True, index=True)
    _unique_source = models.Constraint("UNIQUE(source_key)", "This service already has a charge.")
    _unique_extra = models.Constraint("UNIQUE(extra_id)", "This approval already has a charge.")

    @api.model
    def _record_extra(self, request):
        request.ensure_one()
        if request.state != "approved":
            raise ValidationError(_("A charge requires an approved request."))
        booking = request.booking_id
        assignment = booking.assignment_id.sudo()
        return self.sudo().with_context({}).create({
            "source_key": f"extra:{request.id}", "extra_id": request.id,
            "company_id": booking.company_id.id, "centre_id": booking.centre_id.id,
            "registration": assignment.registration, "billing_partner_id": assignment.billing_partner_id.id,
            "service_date": booking.care_date, "currency_id": assignment.currency_id.id,
            "rate": assignment.extra_rate, "billed_minutes": request.billed_minutes,
            "amount": request.amount, "state": "unbilled" if request.amount else "zero",
        })

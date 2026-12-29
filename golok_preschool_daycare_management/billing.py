from collections import defaultdict
from datetime import timedelta

from dateutil.relativedelta import relativedelta

from odoo import Command, api, fields, models, _
from odoo.exceptions import AccessError, ValidationError

from .booking import serialize_rows
from .child import MANAGEMENT, PREFIX
from .plan import KINDS


def month_bounds(day):
    first = day.replace(day=1)
    return first, first + relativedelta(months=1) - timedelta(days=1)


class Charge(models.Model):
    _inherit = "daycare.charge"

    monthly_id = fields.Many2one("daycare.plan.assignment", readonly=True, ondelete="restrict")
    booking_id = fields.Many2one("daycare.booking", readonly=True, ondelete="restrict", groups=MANAGEMENT)
    assignment_id = fields.Many2one("daycare.plan.assignment", compute="_compute_source", store=True)
    child_id = fields.Many2one("daycare.child", compute="_compute_source", store=True, index=True, groups=MANAGEMENT)
    product_id = fields.Many2one("product.product", compute="_compute_source", store=True)
    kind = fields.Selection(KINDS + [("extra", "Extra Care")], compute="_compute_source", store=True, string="Fee Type")
    period_start = fields.Date(compute="_compute_source", store=True, index=True)
    period_end = fields.Date(compute="_compute_source", store=True)
    quantity = fields.Float(compute="_compute_source", store=True)

    _one_source = models.Constraint(
        "CHECK (num_nonnulls(monthly_id, booking_id, extra_id) = 1)", "A charge must have exactly one source.")
    _one_booking = models.Constraint("UNIQUE(booking_id)", "This booking already has a base fee.")
    _one_month = models.UniqueIndex(
        "(company_id,child_id,period_start) WHERE monthly_id IS NOT NULL",
        "This child already has a base fee for this month.")

    @api.depends("monthly_id", "booking_id", "extra_id", "service_date", "billed_minutes")
    def _compute_source(self):
        # Also populates the original extra-only ledger on module upgrade.
        for row in self:
            booking = row.booking_id or row.extra_id.booking_id
            assignment = row.monthly_id or booking.assignment_id
            row.assignment_id = assignment
            row.child_id = assignment.child_id
            row.product_id = assignment.product_id
            row.kind = "extra" if row.extra_id else assignment.kind
            row.period_start, row.period_end = month_bounds(row.service_date)
            row.quantity = row.billed_minutes / 60 if row.kind in ("hourly", "extra") else 1

    @api.model
    def _check_terms(self, assignment, centre):
        payer, product = assignment.billing_partner_id, assignment.product_id
        company = centre.company_id
        if (assignment.centre_id != centre or assignment.company_id != company
                or assignment.child_id.centre_id != centre or assignment.child_id.company_id != company):
            raise ValidationError(_("The assignment, child and centre must belong to the same company and centre."))
        if not payer or not payer.active or (payer.company_id and payer.company_id != company):
            raise ValidationError(_("Configure an active billing contact for this company."))
        if (not product or not product.active or not product.sale_ok or product.type != "service"
                or (product.company_id and product.company_id != company)):
            raise ValidationError(_("Configure an active service product available for sale in this company."))
        if not assignment.currency_id or not assignment.currency_id.active:
            raise ValidationError(_("Activate the agreed billing currency."))
        payer.with_env(self.env).check_access("read")
        product.with_env(self.env).check_access("read")

    @api.model
    def _base_source(self, assignment, first, booking=None):
        amount = booking.base_amount if booking else assignment.rate
        if assignment.currency_id.is_zero(amount):
            return self.browse()
        key = (f"booking:{booking.id}" if booking else
               f"monthly:{assignment.company_id.id}:{assignment.child_id.id}:{first:%Y-%m}")
        ledger = self.sudo().with_context({})
        existing = ledger.search([("source_key", "=", key)], limit=1)
        if existing:
            return existing
        minutes = 0
        if booking and assignment.kind == "hourly":
            step = int(assignment.rounding)
            minutes = ((booking.minutes + step - 1) // step) * step
        return ledger.create({
            "source_key": key, "monthly_id": False if booking else assignment.id,
            "booking_id": booking.id if booking else False, "company_id": assignment.company_id.id,
            "centre_id": assignment.centre_id.id, "billing_partner_id": assignment.billing_partner_id.id,
            "registration": assignment.registration, "service_date": booking.care_date if booking else first,
            "currency_id": assignment.currency_id.id, "rate": assignment.rate,
            "billed_minutes": minutes, "amount": amount, "state": "unbilled",
        })

    @api.model
    def _eligible(self, selector, day):
        selector.ensure_one()
        if not self.env.user.has_group(PREFIX + "accountant"):
            raise AccessError(_("The Daycare Accountant role is required for charge preview."))
        selector.check_access("read")
        centre = selector.centre_id
        centre.check_access("read")
        if (not centre.active or centre.company_id not in self.env.companies
                or self.env.uid not in centre.sudo().user_ids.ids):
            raise AccessError(_("Choose an active centre assigned to you in an enabled company."))
        # Only the registration is exposed to finance. The child and booking links stay restricted.
        child = selector.sudo().child_id
        first, last = month_bounds(day)
        with self.env.cr.savepoint():
            # A competing generator retries with a fresh transaction under Odoo's repeatable read.
            serialize_rows(child)
            scope = [("child_id", "=", child.id), ("company_id", "=", centre.company_id.id),
                     ("centre_id", "=", centre.id)]
            monthly = self.env["daycare.plan.assignment"].sudo().with_context(active_test=True).search(
                scope + [("kind", "=", "monthly"), ("date_start", "<=", last),
                         "|", ("date_end", "=", False), ("date_end", ">=", first)],
                order="date_start, id", limit=1)
            bookings = self.env["daycare.booking"].sudo().search(scope + [
                ("state", "=", "completed"), ("attendance_state", "=", "completed"),
                ("care_date", ">=", first), ("care_date", "<=", last)], order="care_date,id")
            ledger = self.sudo()
            candidates = ledger.search(scope + [("period_start", "=", first), ("monthly_id", "!=", False)])
            if monthly and not candidates:
                candidates |= self._base_source(monthly, first)
            for booking in bookings:
                if booking.assignment_id.kind != "monthly":
                    candidates |= self._base_source(booking.assignment_id, first, booking)
            if bookings:
                candidates |= ledger.search(scope + [("period_start", "=", first),
                    ("extra_id.booking_id", "in", bookings.ids), ("extra_id.state", "=", "approved")])
            eligible = candidates.filtered(lambda c: c.state == "unbilled" and c.amount > 0)
            for assignment in eligible.assignment_id:
                self._check_terms(assignment, centre)
            result = self.browse(eligible.ids)
            result.check_access("read")
            return result


class BillingPreview(models.TransientModel):
    _name = "daycare.billing.preview"
    _inherit = "daycare.private.record"
    _description = "Monthly Charge Preview"

    centre_id = fields.Many2one("daycare.centre", required=True)
    assignment_id = fields.Many2one("daycare.plan.assignment", string="Child Registration", required=True,
                                    help="Choose any assignment for this registration. All applicable plans are included.")
    day = fields.Date(string="Any Date in Billing Month", default=fields.Date.context_today, required=True)
    charge_ids = fields.Many2many("daycare.charge", readonly=True)
    reviewed = fields.Boolean(readonly=True)
    totals = fields.Char(compute="_compute_totals", string="Pre-tax Total")

    @api.depends("charge_ids.amount", "charge_ids.currency_id")
    def _compute_totals(self):
        for preview in self:
            amounts = defaultdict(float)
            for charge in preview.charge_ids:
                amounts[charge.currency_id] += charge.amount
            preview.totals = "  ·  ".join(
                f"{currency.name} {currency.round(value):,.{currency.decimal_places}f}"
                for currency, value in amounts.items())

    def action_preview(self):
        self.ensure_one()
        self.check_access("read")
        self.assignment_id.check_access("read")
        if self.centre_id != self.assignment_id.centre_id:
            raise ValidationError(_("Choose a child registration at this centre."))
        charges = self.env["daycare.charge"]._eligible(self.assignment_id, self.day)
        self.write({"charge_ids": [Command.set(charges.ids)], "reviewed": True})
        return {"type": "ir.actions.act_window", "name": _("Charge Preview"), "res_model": self._name,
                "res_id": self.id, "view_mode": "form", "target": "new"}


from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError

from .booking import local_time
from .child import PREFIX
from .billing import month_bounds


class Room(models.Model):
    _inherit = "daycare.room"

    available_now = fields.Integer(compute="_compute_available_now", string="Available Now")

    @api.depends("capacity", "reserved_now")
    def _compute_available_now(self):
        for room in self:
            room.available_now = max(0, room.capacity - room.reserved_now)


class Centre(models.Model):
    _inherit = "daycare.centre"

    @api.model
    def dashboard(self, centre_id=False, room_id=False, start=False, end=False):
        user = self.env.user
        operations = any(user.has_group(PREFIX + role) for role in ("manager", "admin", "reception"))
        care = user.has_group(PREFIX + "caregiver")
        finance = user.has_group(PREFIX + "accountant") and user.has_group("account.group_account_invoice")
        if not (operations or care or finance):
            raise AccessError(_("No dashboard access."))
        centres = self.search([("active", "=", True)], order="company_id,name,id")
        if not operations and not care:
            centres = centres.filtered(lambda c: user.id in c.sudo().user_ids.ids)
        centre = self.browse(centre_id) if centre_id else centres[:1]
        if centre_id and centre not in centres:
            raise AccessError(_("Select an assigned centre."))
        if not centre:
            return {"centres": [], "rooms": [], "cards": []}
        now = fields.Datetime.now()
        local = local_time(now, centre)
        first, last = month_bounds(local.date())
        start = fields.Date.to_date(start) or first
        end = fields.Date.to_date(end) or last
        if start > end or end == datetime.max.date():
            raise ValidationError(_("Choose a valid date range."))
        base = [("company_id", "=", centre.company_id.id), ("centre_id", "=", centre.id)]
        rooms = self.env["daycare.room"].search(base + [("active", "=", True)]) if operations or care else self.env["daycare.room"]
        if room_id and room_id not in rooms.ids:
            raise AccessError(_("Select an accessible room at this centre."))
        cards = []
        def add(key, label, model, domain, detail, value=None, view=False):
            count = self.env[model].search_count(domain)
            cards.append(dict(key=key, label=label, value=count if value is None else value,
                              count=count, detail=detail, model=model, domain=domain,
                              view=self.env.ref("golok_preschool_daycare_management." + view).id if view else False))

        if operations or care:
            add("children", "Active children", "daycare.child", base + [("active", "=", True), ("state", "=", "active")],
                "Centre enrolment" if operations else "Assigned to you")
        if operations:
            scope = base + ([("room_id", "=", room_id)] if room_id else [])
            period = f"{start:%d %b %Y} – {end:%d %b %Y}"
            add("bookings", "Bookings", "daycare.booking", scope + [
                ("care_date", ">=", str(start)), ("care_date", "<=", str(end))], period)
            add("attendance", "In care", "daycare.attendance", scope + [("departure", "=", False)], "Live · open visits",
                view="attendance_report_list")
            def midnight(day):
                return datetime.combine(day, datetime.min.time(), ZoneInfo(centre.tz)).astimezone(
                    timezone.utc).replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")
            add("pickup", "Completed pickups", "daycare.handover", base + [
                ("verified_at", ">=", midnight(start)), ("verified_at", "<", midnight(end + timedelta(days=1)))
            ] + ([("attendance_id.room_id", "=", room_id)] if room_id else []), period)
        if operations or care:
            room_domain = base + [("active", "=", True)] + ([("id", "=", room_id)] if room_id else [])
            selected = rooms.filtered(lambda r: not room_id or r.id == room_id)
            add("places", "Available places", "daycare.room", room_domain, "Live · after reservations",
                sum(selected.mapped("available_now")), "occupancy_list")
        if operations:
            add("extra", "Pending extensions", "daycare.extra", scope + [("state", "=", "pending")], "Live · awaiting decision")
        if finance and user.id in centre.sudo().user_ids.ids:
            invoices = [("daycare_centre_id", "=", centre.id), ("company_id", "=", centre.company_id.id),
                        ("move_type", "=", "out_invoice"), ("state", "=", "posted")]
            add("posted", "Posted invoices", "account.move", invoices + [
                ("invoice_date", ">=", str(first)), ("invoice_date", "<=", str(last))], first.strftime("Centre · %B %Y"))
            unpaid = invoices + [("amount_residual", ">", 0)]
            rows = self.env["account.move"].search(unpaid)
            for currency in (rows.currency_id or centre.company_id.currency_id):
                group = rows.filtered(lambda m: m.currency_id == currency)
                total = currency.round(sum(group.mapped("amount_residual")))
                add("balance_" + currency.name, "Outstanding · " + currency.name, "account.move",
                    unpaid + [("currency_id", "=", currency.id)], "Centre · all invoice dates",
                    f"{total:,.{currency.decimal_places}f}", "outstanding_list")
        return dict(centres=[dict(id=c.id, name=c.name, company=c.company_id.name, companyId=c.company_id.id) for c in centres],
                    rooms=[dict(id=r.id, name=r.name) for r in rooms], centre=centre.id, room=room_id,
                    start=str(start), end=str(end), stamp=local.strftime("%d %b %Y · %H:%M ") + centre.tz,
                    cards=cards, operations=operations)


class RegisterReport(models.AbstractModel):
    _name = "report.golok_preschool_daycare_management.registration_pdf"
    _description = "Child Registration Report"
    _target = "daycare.child"

    def _get_report_values(self, docids, data=None):
        if not docids or not any(self.env.user.has_group(PREFIX + r) for r in ("admin", "manager")):
            raise AccessError(_("Management must select records to print."))
        docs = self.env[self._target].browse(docids)
        docs.check_access("read")
        if not docs or docs != docs.exists():
            raise AccessError(_("Report records unavailable."))
        return {"docs": docs, "stamp": lambda dt, centre: local_time(dt, centre).strftime("%d %b %Y · %H:%M") if dt else "Open"}


class AttendanceReport(models.AbstractModel):
    _name = "report.golok_preschool_daycare_management.attendance_pdf"
    _inherit = "report.golok_preschool_daycare_management.registration_pdf"
    _description = "Attendance Report"
    _target = "daycare.attendance"


class PickupReport(models.AbstractModel):
    _name = "report.golok_preschool_daycare_management.pickup_pdf"
    _inherit = "report.golok_preschool_daycare_management.registration_pdf"
    _description = "Pickup Report"
    _target = "daycare.handover"

class BillingAnalysis(models.TransientModel):
    _name = "daycare.billing.analysis"
    _description = "Monthly Billing Filters"

    centre_id = fields.Many2one("daycare.centre", required=True)
    currency_id = fields.Many2one("res.currency", required=True)

    def action_open(self):
        self.ensure_one()
        self.check_access("read")
        self.env["daycare.invoice.source"]._require_finance(self.centre_id)
        return {"type": "ir.actions.act_window", "name": _("Monthly Billing · %s", self.currency_id.name),
                "res_model": "daycare.charge", "views": [
                    (self.env.ref("golok_preschool_daycare_management.monthly_pivot").id, "pivot"), (False, "list")],
                "domain": [("centre_id", "=", self.centre_id.id), ("currency_id", "=", self.currency_id.id),
                           ("state", "in", ["reserved", "billed"])], "context": {"create": False}}

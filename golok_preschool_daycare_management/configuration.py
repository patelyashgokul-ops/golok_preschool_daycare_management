from zoneinfo import available_timezones

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError


ADMIN = "golok_preschool_daycare_management.group_admin"
BILLING = ADMIN + ",golok_preschool_daycare_management.group_accountant"
WEEK = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


class Centre(models.Model):
    _name = "daycare.centre"
    _description = "Daycare Centre"
    _check_company_auto = True
    _order = "name, id"

    name = fields.Char(required=True)
    code = fields.Char(required=True, copy=False)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company,
                                 ondelete="restrict", index=True)
    tz = fields.Selection([(tz, tz) for tz in sorted(available_timezones())],
                          string="Time Zone", required=True, default="Asia/Kolkata")
    opening_hour = fields.Float(required=True, default=8)
    closing_hour = fields.Float(required=True, default=20)
    monday = fields.Boolean(default=True)
    tuesday = fields.Boolean(default=True)
    wednesday = fields.Boolean(default=True)
    thursday = fields.Boolean(default=True)
    friday = fields.Boolean(default=True)
    saturday = fields.Boolean()
    sunday = fields.Boolean()
    user_ids = fields.Many2many("res.users", string="Assigned Staff", groups=ADMIN,
                                check_company=True, domain="[('share', '=', False)]",
                                help="Assign internal users here after granting their daycare roles.")
    rounding = fields.Selection([("30", "30 minutes"), ("60", "60 minutes")],
                                string="Extra Care Rounding", required=True, default="30")
    billing_day = fields.Integer(string="Monthly Billing Day", default=1, required=True, groups=BILLING,
                                 help="Day of the month from 1 to 28, valid in every month.")
    journal_id = fields.Many2one("account.journal", string="Sales Journal", groups=BILLING,
                                 check_company=True, ondelete="restrict",
                                 domain="[('type', '=', 'sale'), ('company_id', '=', company_id)]")

    _company_code = models.Constraint("UNIQUE(company_id, code)", "Centre codes must be unique per company.")

    def _clean_code(self, code):
        value = (code or "").strip().upper()
        if not value:
            raise ValidationError(self.env._("Enter a centre code."))
        return value

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("journal_id") or self.env.context.get("default_journal_id"):
                self._check_journal_permission()
        return super().create([dict(vals, code=self._clean_code(vals.get("code"))) for vals in vals_list])

    def _check_journal_permission(self):
        if not (self.env.su or self.env.user.has_group("account.group_account_invoice")
                or self.env.user.has_group("account.group_account_readonly")):
            raise AccessError(_("Native accounting access is required to change the sales journal."))

    def write(self, vals):
        self.check_access("write")
        if "journal_id" in vals:
            self._check_journal_permission()
        if "company_id" in vals and any(c.company_id.id != vals["company_id"] for c in self):
            raise ValidationError(_("Archive the centre instead of transferring its company."))
        if "code" in vals:
            vals = dict(vals, code=self._clean_code(vals["code"]))
        return super().write(vals)

    @api.constrains("opening_hour", "closing_hour", *WEEK)
    def _check_calendar(self):
        for centre in self:
            if not 0 <= centre.opening_hour < centre.closing_hour <= 24:
                raise ValidationError(_("Choose opening and closing hours within one day, in that order."))
            if not any(centre[day] for day in WEEK):
                raise ValidationError(_("Select at least one working day."))

    @api.constrains("user_ids")
    def _check_staff(self):
        for centre in self:
            if any(user.share for user in centre.with_context(active_test=False).user_ids):
                raise ValidationError(_("Only internal users can be assigned to a centre."))

    @api.constrains("billing_day", "journal_id", "company_id")
    def _check_billing(self):
        for centre in self:
            if not 1 <= centre.billing_day <= 28:
                raise ValidationError(_("Choose a billing day from 1 to 28."))
            journal = centre.journal_id
            if journal:
                journal.check_access("read")
            if journal and (journal.company_id.id != centre.company_id.id or journal.type != "sale"):
                raise ValidationError(_("Use a sales journal from the centre's company."))


class CentreMaster(models.AbstractModel):
    _name = "daycare.centre.master"
    _description = "Centre Configuration"
    _order = "name, id"

    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    centre_id = fields.Many2one("daycare.centre", required=True, ondelete="restrict", index=True)
    company_id = fields.Many2one(related="centre_id.company_id", store=True, index=True)

    @api.constrains("centre_id", "company_id")
    def _check_centre(self):
        for record in self:
            centre = record.centre_id
            centre.check_access("read")
            if record.company_id != centre.company_id:
                raise ValidationError(_("The company must match the centre."))
            if not centre.active:
                raise ValidationError(_("Select an active centre."))

    def write(self, vals):
        self.check_access("write")
        if "centre_id" in vals and any(r.centre_id.id != vals["centre_id"] for r in self):
            raise ValidationError(_("Archive the record and create a new one in the other centre."))
        return super().write(vals)


class AgeGroup(models.Model):
    _name = "daycare.age.group"
    _inherit = "daycare.centre.master"
    _description = "Age Group"

    min_months = fields.Integer(string="Minimum Age (Months)", required=True, default=0)
    max_months = fields.Integer(string="Maximum Age (Months)", required=True)

    @api.constrains("min_months", "max_months")
    def _check_range(self):
        for group in self:
            if not 0 <= group.min_months < group.max_months:
                raise ValidationError(_("Enter non-negative ages with the maximum above the minimum."))


class Holiday(models.Model):
    _name = "daycare.holiday"
    _inherit = "daycare.centre.master"
    _description = "Centre Holiday"
    _order = "date, id"

    date = fields.Date(required=True)
    _date_unique = models.Constraint("UNIQUE(centre_id, date)", "This centre already has a holiday on that date.")


class ActivityType(models.Model):
    _name = "daycare.activity.type"
    _inherit = "daycare.centre.master"
    _description = "Activity Type"


class MealType(models.Model):
    _name = "daycare.meal.type"
    _inherit = "daycare.centre.master"
    _description = "Meal Type"


class Attachment(models.Model):
    _inherit = "ir.attachment"

    @api.constrains("res_model", "res_id", "public", "access_token")
    def _check_daycare_configuration(self):
        # Private files stay in protected columns, without shareable attachment links.
        for attachment in self:
            if attachment.res_model in {
                "daycare.centre", "daycare.holiday", "daycare.age.group",
                "daycare.activity.type", "daycare.meal.type",
                "daycare.child", "daycare.guardian", "daycare.child.history",
                "daycare.health", "daycare.dietary", "daycare.allergy",
                "daycare.plan", "daycare.plan.assignment",
                "daycare.room", "daycare.booking",
                "daycare.booking.history", "daycare.booking.change", "daycare.booking.generate",
                "daycare.attendance",
                "daycare.extra", "daycare.charge",
                "daycare.ingredient", "daycare.meal", "daycare.daily",
                "daycare.pickup.authorization", "daycare.pickup.decision", "daycare.pickup",
                "daycare.handover", "daycare.handover.correction", "daycare.billing.preview", "daycare.invoice.source",
            }:
                raise ValidationError(_("Standalone attachments are disabled for this daycare record."))

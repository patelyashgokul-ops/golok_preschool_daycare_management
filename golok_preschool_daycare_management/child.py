from dateutil.relativedelta import relativedelta

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError

PREFIX = "golok_preschool_daycare_management.group_"
MANAGEMENT = PREFIX + "admin," + PREFIX + "manager"
FRONT = MANAGEMENT + "," + PREFIX + "reception"


class PrivateRecord(models.AbstractModel):
    _name = "daycare.private.record"
    _description = "Private Daycare Record"

    def _export_rows(self, fields, *, _is_toplevel_call=True):
        raise AccessError(_("Export is disabled for private daycare records."))

    def _is_manager(self):
        return self.env.su or any(self.env.user.has_group(group) for group in MANAGEMENT.split(","))


class Child(models.Model):
    _name = "daycare.child"
    _inherit = "daycare.private.record"
    _description = "Daycare Child"
    _order = "name, id"
    _check_company_auto = True
    _rec_names_search = ["name", "registration"]

    registration = fields.Char(required=True, readonly=True, copy=False, index=True, default="New")
    name = fields.Char(required=True)
    centre_id = fields.Many2one("daycare.centre", required=True, ondelete="restrict", index=True)
    company_id = fields.Many2one(related="centre_id.company_id", store=True, index=True)
    age_group_id = fields.Many2one("daycare.age.group", required=True, ondelete="restrict")
    birth_date = fields.Date(required=True, groups=FRONT)
    age = fields.Integer(compute="_compute_age", string="Age (Years)", groups=FRONT)
    admission_date = fields.Date(required=True, default=fields.Date.context_today, groups=FRONT)
    state = fields.Selection([("draft", "Draft"), ("active", "Active")], default="draft",
                             required=True, readonly=True, copy=False)
    active = fields.Boolean(default=True)
    photo = fields.Image(attachment=False, max_width=1024, max_height=1024, groups=FRONT, exportable=False)
    document = fields.Binary(attachment=False, groups=FRONT, exportable=False)
    guardian_ids = fields.One2many("daycare.guardian", "child_id", groups=FRONT)
    billing_partner_id = fields.Many2one("res.partner", string="Billing Contact", groups=FRONT,
                                         ondelete="restrict", check_company=True)
    sibling_id = fields.Many2one("daycare.child", groups=FRONT, ondelete="restrict")
    sibling_ids = fields.One2many("daycare.child", "sibling_id", string="Linked Siblings", groups=FRONT)
    caregiver_ids = fields.Many2many("res.users", string="Assigned Caregivers", groups=MANAGEMENT,
                                     check_company=True)
    allergy_ids = fields.One2many("daycare.allergy", "child_id", groups=MANAGEMENT)
    dietary_ids = fields.One2many("daycare.dietary", "child_id", groups=MANAGEMENT)
    health_ids = fields.One2many("daycare.health", "child_id", groups=MANAGEMENT)
    care_alert = fields.Boolean(compute="_compute_alert", groups=FRONT, string="Care Alert")
    history_ids = fields.One2many("daycare.child.history", "child_id", groups=MANAGEMENT, readonly=True)

    _unique_registration = models.Constraint("UNIQUE(registration)", "Registration must be unique.")

    @api.depends("birth_date", "centre_id.tz")
    def _compute_age(self):
        for child in self:
            today = fields.Date.context_today(child.with_context(tz=child.centre_id.tz or "UTC"))
            child.age = relativedelta(today, child.birth_date).years if child.birth_date else 0

    @api.depends("allergy_ids.active", "dietary_ids.active", "health_ids.active")
    def _compute_alert(self):
        for child in self:
            # Expose only a flag to reception. Raw care data never enters the child response.
            private = child.sudo().with_context(active_test=True)
            child.care_alert = bool(private.allergy_ids or private.dietary_ids or private.health_ids)

    @api.constrains("birth_date", "admission_date")
    def _check_dates(self):
        for child in self:
            today = fields.Date.context_today(child.with_context(tz=child.centre_id.tz or "UTC"))
            if child.birth_date > today or child.birth_date > child.admission_date:
                raise ValidationError(_("Birth must not be in the future or after admission."))

    @api.constrains("centre_id", "company_id", "age_group_id", "sibling_id", "caregiver_ids")
    def _check_links(self):
        for child in self:
            child.centre_id.check_access("read")
            child.age_group_id.check_access("read")
            if (not child.centre_id.active or child.company_id != child.centre_id.company_id
                    or child.age_group_id.centre_id != child.centre_id or not child.age_group_id.active):
                raise ValidationError(_("Select an active age group at this centre."))
            if child.sibling_id:
                child.sibling_id.check_access("read")
                if child.sibling_id == child or child.sibling_id.centre_id != child.centre_id:
                    raise ValidationError(_("Select another child at this centre."))
            for user in child.sudo().caregiver_ids:
                if user not in child.centre_id.sudo().user_ids or not user.has_group(PREFIX + "caregiver"):
                    raise ValidationError(_("Assign only caregivers who work at this centre."))

    def _validate_activation(self):
        for child in self:
            links = child.with_context(active_test=False).guardian_ids.filtered("active")
            if len(links.filtered("is_primary")) != 1:
                raise ValidationError(_("Select exactly one primary guardian."))
            if child.billing_partner_id not in links.partner_id:
                raise ValidationError(_("Choose a billing contact from the linked guardians."))
            if not child.centre_id.active or not child.age_group_id.active:
                raise ValidationError(_("The centre and age group must be active."))

    def _log_event(self, event):
        # Immutable, minimal metadata. Never copy private text or document content.
        self.env["daycare.child.history"].sudo().with_context({}).create([
            {"child_id": child.id, "actor_id": self.env.uid, "event": event} for child in self
        ])

    @api.model_create_multi
    def create(self, vals_list):
        self.check_access("create")
        prepared = []
        for vals in vals_list:
            if vals.get("state", "draft") != "draft" or not vals.get("active", True):
                raise AccessError(_("Children must start as active draft records."))
            number = self.env["ir.sequence"].next_by_code("daycare.child")
            if not number:
                raise ValidationError(_("The registration sequence is missing."))
            prepared.append(dict(vals, registration=number, state="draft", active=True))
        children = super().create(prepared)
        children._log_event("registered")
        return children

    def _check_editable(self):
        self.check_access("write")
        if not self._is_manager() and any(c.state != "draft" or not c.active for c in self):
            raise AccessError(_("Reception can edit only unarchived drafts."))

    def write(self, vals):
        self._check_editable()
        if {"state", "registration", "company_id"} & vals.keys():
            raise AccessError(_("Registration, status and company cannot be edited directly."))
        if "centre_id" in vals and any(c.centre_id.id != vals["centre_id"] for c in self):
            raise ValidationError(_("A child cannot be moved to another centre."))
        if "active" in vals and not self._is_manager():
            raise AccessError(_("Only management may archive or restore children."))
        result = super().write(vals)
        self.filtered(lambda c: c.active and c.state == "active")._validate_activation()
        event = ("restored" if vals["active"] else "archived") if "active" in vals else "updated"
        self._log_event(event)
        return result

    def action_activate(self):
        self.check_access("write")
        if not self._is_manager():
            raise AccessError(_("Only management may activate children."))
        if any(not c.active or c.state != "draft" for c in self):
            raise ValidationError(_("Only unarchived drafts can be activated."))
        self._validate_activation()
        super().write({"state": "active"})
        self._log_event("activated")
        return True


class ChildLink(models.AbstractModel):
    _name = "daycare.child.link"
    _inherit = "daycare.private.record"
    _description = "Child Record Link"

    child_id = fields.Many2one("daycare.child", required=True, index=True, ondelete="restrict")
    centre_id = fields.Many2one(related="child_id.centre_id", store=True, index=True)
    company_id = fields.Many2one(related="child_id.company_id", store=True, index=True)

    @api.constrains("child_id", "company_id", "centre_id")
    def _check_owner(self):
        for record in self:
            record.child_id.check_access("read")
            if record.centre_id != record.child_id.centre_id or record.company_id != record.child_id.company_id:
                raise ValidationError(_("Company and centre must match the child."))

    def _after_change(self):
        children = self.child_id
        children._check_editable()
        if self._name == "daycare.guardian":
            children.filtered(lambda c: c.active and c.state == "active")._validate_activation()
            children._log_event("guardian")
        else:
            children._log_event("care")

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        if self._name != "daycare.child.history":
            records._after_change()
        return records

    def write(self, vals):
        self.check_access("write")
        if {"centre_id", "company_id", "child_id"} & vals.keys():
            raise AccessError(_("Linked child and centre cannot be changed."))
        result = self._write_link(vals)
        self._after_change()
        return result

    def _write_link(self, vals):
        return super().write(vals)


class Guardian(models.Model):
    _name = "daycare.guardian"
    _inherit = "daycare.child.link"
    _description = "Child Guardian"
    _rec_name = "partner_id"
    _check_company_auto = True

    partner_id = fields.Many2one("res.partner", required=True, ondelete="restrict", check_company=True)
    relationship = fields.Char(required=True)
    is_primary = fields.Boolean(string="Primary Guardian")
    emergency = fields.Boolean(string="Emergency Contact")
    active = fields.Boolean(default=True)
    _unique_guardian = models.Constraint("UNIQUE(child_id, partner_id)", "This guardian is already linked.")
    _one_primary = models.UniqueIndex("(child_id) WHERE active AND is_primary", "Only one primary guardian is allowed.")

    def action_make_primary(self):
        self.ensure_one()
        self.check_access("write")
        child = self.child_id
        child._check_editable()
        if not self.active or not child.active:
            raise ValidationError(_("Restore the child and guardian before changing the primary contact."))
        # Switch both flags in one transaction. Validate the final pair only.
        current = child.with_context(active_test=True).guardian_ids.filtered("is_primary")
        with self.env.cr.savepoint():
            if current:
                current._write_link({"is_primary": False})
            self._write_link({"is_primary": True})
            self._after_change()
        return True

    @api.constrains("partner_id", "company_id")
    def _check_partner(self):
        for link in self:
            link.partner_id.check_access("read")
            if link.partner_id.company_id and link.partner_id.company_id != link.company_id:
                raise ValidationError(_("Select a contact from the child's company."))


class CareRecord(models.AbstractModel):
    _name = "daycare.care.record"
    _inherit = "daycare.child.link"
    _description = "Restricted Care Record"
    _rec_name = "child_id"

    active = fields.Boolean(default=True)
    instruction = fields.Text(string="Caregiver Instruction", required=True, exportable=False)
    notes = fields.Text(string="Private Notes", groups=MANAGEMENT, exportable=False)


class Allergy(models.Model):
    _name = "daycare.allergy"
    _inherit = "daycare.care.record"
    _description = "Reported Allergy"


class Dietary(models.Model):
    _name = "daycare.dietary"
    _inherit = "daycare.care.record"
    _description = "Dietary Requirement"


class Health(models.Model):
    _name = "daycare.health"
    _inherit = "daycare.care.record"
    _description = "Health Instruction"


class ChildHistory(models.Model):
    _name = "daycare.child.history"
    _inherit = "daycare.child.link"
    _description = "Child History"
    _order = "create_date desc, id desc"
    _rec_name = "event"

    actor_id = fields.Many2one("res.users", required=True, ondelete="restrict")
    event = fields.Selection([
        ("registered", "Registered"), ("activated", "Activated"), ("updated", "Details Updated"),
        ("guardian", "Guardian Updated"), ("care", "Care Record Updated"),
        ("archived", "Archived"), ("restored", "Restored"),
    ], required=True)

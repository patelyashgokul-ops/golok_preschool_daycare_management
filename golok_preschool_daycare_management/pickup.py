from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError

from .booking import local_time, serialize_rows
from .child import MANAGEMENT, PREFIX


METHODS = [("known", "Personally recognized"), ("photo", "Matched authorization photo"),
           ("document", "Inspected photo ID in person")]


def require_reception(env):
    if not env.user.has_group(PREFIX + "reception"):
        raise AccessError(env._("Only a receptionist can record or complete pickup."))


class Guardian(models.Model):
    _inherit = "daycare.guardian"

    may_authorize = fields.Boolean(string="May Authorize Pickup", groups=MANAGEMENT, copy=False)

    def write(self, vals):
        if "partner_id" in vals:
            self.check_access("write")
            if any(g.partner_id.id != vals["partner_id"] and g.sudo().may_authorize for g in self):
                raise ValidationError(_("Withdraw pickup permission before replacing this guardian."))
        return super().write(vals)


class Authorization(models.Model):
    _name = "daycare.pickup.authorization"
    _inherit = "daycare.private.record"
    _description = "Pickup Authorization"
    _order = "id desc"

    name = fields.Char(string="Authorized Person", required=True)
    relationship = fields.Char(required=True)
    phone = fields.Char(required=True, exportable=False)
    photo = fields.Image(attachment=False, max_width=512, max_height=512, exportable=False)
    child_id = fields.Many2one("daycare.child", required=True, ondelete="restrict", index=True)
    centre_id = fields.Many2one(related="child_id.centre_id", store=True)
    company_id = fields.Many2one(related="child_id.company_id", store=True)
    guardian_id = fields.Many2one("daycare.guardian", required=True, ondelete="restrict")
    authorizer_id = fields.Many2one("res.partner", readonly=True, ondelete="restrict")
    evidence = fields.Char(string="Permission Reference", required=True, exportable=False)
    valid_from = fields.Date(required=True)
    valid_until = fields.Date(required=True)
    state = fields.Selection([("pending", "Pending"), ("active", "Active"), ("revoked", "Revoked")],
                             default="pending", readonly=True, required=True, index=True)
    activated_by = fields.Many2one("res.users", readonly=True, ondelete="restrict")
    activated_at = fields.Datetime(readonly=True)
    activation_reason = fields.Text(readonly=True)
    revoked_by = fields.Many2one("res.users", readonly=True, ondelete="restrict")
    revoked_at = fields.Datetime(readonly=True)
    revocation_reason = fields.Text(readonly=True)

    @api.depends("name", "relationship", "valid_until")
    def _compute_display_name(self):
        for record in self:
            record.display_name = "%s (%s) · %s · #%s" % (
                record.name, record.relationship, record.valid_until, record.id)

    def _guardian_valid(self):
        self.ensure_one()
        guardian = self.guardian_id
        guardian.check_access("read")
        child = self.child_id
        child.check_access("read")
        return (child.active and child.state == "active" and child.centre_id.active
                and guardian.child_id == child and guardian.active and guardian.sudo().may_authorize
                and guardian.partner_id == self.authorizer_id and guardian.partner_id.active)

    def _valid_for(self, child, now):
        self.ensure_one()
        return (self.state == "active" and self.child_id == child and self._guardian_valid()
                and self.valid_from <= local_time(now, self.centre_id).date() <= self.valid_until)

    @api.model_create_multi
    def create(self, vals_list):
        require_reception(self.env)
        prepared = []
        for vals in vals_list:
            guardian = self.env["daycare.guardian"].browse(vals.get("guardian_id"))
            if not guardian:
                raise ValidationError(_("Select the guardian granting permission."))
            guardian.check_access("read")
            prepared.append(dict(vals, state="pending", authorizer_id=guardian.partner_id.id,
                                 activated_by=False, activated_at=False, activation_reason=False,
                                 revoked_by=False, revoked_at=False, revocation_reason=False))
        with self.env.cr.savepoint():
            records = super().create(prepared)
            for record in records:
                if not record._guardian_valid():
                    raise ValidationError(_("Choose a permitted, active guardian of this child."))
                if record.valid_until < record.valid_from or not all(
                        (record[k] or "").strip() for k in ("name", "relationship", "phone", "evidence")):
                    raise ValidationError(_("Enter contact, relationship, permission reference and a valid date range."))
            return records

    def write(self, vals):
        raise AccessError(_("Use a manager decision. Replace incorrect authorizations with a new request."))

    def _decide(self, decision, reason):
        self.ensure_one()
        self.check_access("read")
        if not self._is_manager() or decision not in ("activate", "revoke"):
            raise AccessError(_("Management approval is required."))
        if not (reason or "").strip():
            raise ValidationError(_("Enter a reason for this decision."))
        serialize_rows(self)
        now = fields.Datetime.now()
        if decision == "activate":
            serialize_rows(self.guardian_id)
            if (self.state != "pending" or not self._guardian_valid()
                    or self.valid_until < local_time(now, self.centre_id).date()):
                raise ValidationError(_("Only an unexpired pending request with guardian permission can be activated."))
            values = dict(state="active", activated_by=self.env.uid, activated_at=now, activation_reason=reason.strip())
        else:
            if self.state == "revoked":
                raise ValidationError(_("Already revoked."))
            values = dict(state="revoked", revoked_by=self.env.uid, revoked_at=now, revocation_reason=reason.strip())
        super(Authorization, self.sudo()).write(values)


class Decision(models.TransientModel):
    _name = "daycare.pickup.decision"
    _description = "Decide Pickup Authorization"

    authorization_id = fields.Many2one("daycare.pickup.authorization", required=True)
    decision = fields.Selection([("activate", "Activate"), ("revoke", "Revoke")], required=True)
    reason = fields.Text(required=True)

    def action_apply(self):
        self.ensure_one()
        self.check_access("read")
        self.authorization_id._decide(self.decision, self.reason)
        return {"type": "ir.actions.act_window_close"}


class Pickup(models.TransientModel):
    _name = "daycare.pickup"
    _inherit = "daycare.private.record"
    _description = "Verify Pickup"

    attendance_id = fields.Many2one("daycare.attendance", required=True)
    child_id = fields.Many2one(related="attendance_id.child_id", compute_sudo=False)
    available_ids = fields.Many2many("daycare.pickup.authorization", compute="_compute_available")
    authorization_id = fields.Many2one("daycare.pickup.authorization", required=True)
    relationship = fields.Char(compute="_compute_identity")
    phone = fields.Char(compute="_compute_identity")
    photo = fields.Image(compute="_compute_identity", attachment=False)
    evidence = fields.Char(compute="_compute_identity")
    method = fields.Selection(METHODS, required=True)
    verified = fields.Boolean(string="I checked this person's identity in person")

    @api.depends_context("uid")
    @api.depends("attendance_id", "authorization_id")
    def _compute_identity(self):
        for wizard in self:
            auth = wizard.authorization_id
            if auth:
                wizard._check_sources()
            wizard.relationship = auth.relationship
            wizard.phone = auth.phone
            wizard.photo = auth.photo
            wizard.evidence = auth.evidence

    @api.constrains("attendance_id", "authorization_id")
    def _check_sources(self):
        for wizard in self:
            wizard.attendance_id.check_access("read")
            wizard.authorization_id.check_access("read")
            centre = wizard.authorization_id.centre_id
            if (not wizard.attendance_id or centre != wizard.attendance_id.centre_id
                    or self.env.uid not in centre.sudo().user_ids.ids
                    or centre.company_id not in self.env.companies):
                raise AccessError(_("Select a visit and authorization from your assigned centre."))

    @api.depends("attendance_id")
    def _compute_available(self):
        for wizard in self:
            auth = self.env["daycare.pickup.authorization"]
            visit = wizard.attendance_id
            if visit and not visit.departure:
                visit.check_access("read")
                now = fields.Datetime.now()
                auth = auth.search([("child_id", "=", visit.child_id.id), ("state", "=", "active")]).filtered(
                    lambda a: a._valid_for(visit.child_id, now))
            wizard.available_ids = auth

    def action_handover(self):
        self.ensure_one()
        require_reception(self.env)
        self.check_access("read")
        visit, auth = self.attendance_id, self.authorization_id
        if not visit or not auth or not self.verified or not self.method:
            raise ValidationError(_("Select an authorization and confirm physical identity verification."))
        with self.env.cr.savepoint():
            self._check_sources()
            booking = visit.booking_id
            booking.check_access("write")
            # Same reservation order as check-in and transfers, then visit, permission and guardian.
            booking._lock_reservations()
            serialize_rows(visit)
            serialize_rows(auth)
            serialize_rows(auth.guardian_id)
            now = fields.Datetime.now()
            if visit.departure or booking.state != "confirmed" or booking.attendance_state != "in_care":
                raise ValidationError(_("This visit is no longer open."))
            if not auth._valid_for(visit.child_id, now):
                raise ValidationError(_("Pickup authorization is invalid, revoked or outside its validity dates."))
            if self.method == "photo" and not auth.photo:
                raise ValidationError(_("There is no authorization photo to compare."))
            proof = self.env["daycare.handover"].sudo().with_context({}).create({
                "attendance_id": visit.id, "authorization_id": auth.id, "person": auth.name,
                "relationship": auth.relationship, "evidence": auth.evidence,
                "guardian": auth.authorizer_id.name, "method": self.method,
                "verified_by": self.env.uid, "verified_at": now,
            })
            visit._close_for_handover(proof, now)
        return {"type": "ir.actions.act_window_close"}


class Handover(models.Model):
    _name = "daycare.handover"
    _inherit = "daycare.private.record"
    _description = "Verified Handover"
    _rec_name = "person"
    _order = "verified_at desc, id desc"

    attendance_id = fields.Many2one("daycare.attendance", required=True, ondelete="restrict")
    authorization_id = fields.Many2one("daycare.pickup.authorization", required=True, ondelete="restrict")
    child_id = fields.Many2one(related="attendance_id.child_id", compute_sudo=False, store=True)
    centre_id = fields.Many2one(related="attendance_id.centre_id", store=True)
    company_id = fields.Many2one(related="attendance_id.company_id", store=True)
    person = fields.Char(required=True)
    relationship = fields.Char(required=True)
    guardian = fields.Char(required=True)
    evidence = fields.Char(required=True, exportable=False)
    method = fields.Selection(METHODS, required=True)
    verified_by = fields.Many2one("res.users", required=True, ondelete="restrict")
    verified_at = fields.Datetime(required=True)
    corrections = fields.One2many("daycare.handover.correction", "handover_id", groups=MANAGEMENT)
    _one = models.Constraint("UNIQUE(attendance_id)", "A visit can have only one handover.")


class Correction(models.Model):
    _name = "daycare.handover.correction"
    _inherit = "daycare.private.record"
    _description = "Handover Correction"
    _rec_name = "reason"
    _order = "id desc"

    handover_id = fields.Many2one("daycare.handover", required=True, ondelete="restrict")
    reason = fields.Char(required=True)
    correction = fields.Text(required=True)

    @api.constrains("handover_id", "reason", "correction")
    def _check_correction(self):
        for entry in self:
            entry.handover_id.check_access("read")
            if not (entry.reason or "").strip() or not (entry.correction or "").strip():
                raise ValidationError(_("Explain the correction and its reason. The original handover remains unchanged."))

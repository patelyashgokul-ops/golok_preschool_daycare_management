from odoo import api, fields, models, Command, _
from odoo.exceptions import AccessError, ValidationError

from .booking import serialize_rows
from .child import PREFIX


class InvoiceSource(models.Model):
    _name = "daycare.invoice.source"
    _inherit = "daycare.private.record"
    _description = "Daycare Invoice Source History"
    _rec_name = "charge_id"

    charge_id = fields.Many2one("daycare.charge", required=True, ondelete="restrict", index=True)
    centre_id = fields.Many2one(related="charge_id.centre_id", store=True)
    company_id = fields.Many2one(related="charge_id.company_id", store=True)
    move_id = fields.Many2one("account.move", required=True, ondelete="restrict", index=True)
    line_id = fields.Many2one("account.move.line", required=True, ondelete="restrict")
    registration = fields.Char(required=True)
    payer = fields.Char(required=True)
    period_start = fields.Date(required=True)
    period_end = fields.Date(required=True)
    active_claim = fields.Boolean(default=True)
    released_by = fields.Many2one("res.users", ondelete="restrict")
    released_at = fields.Datetime()
    release_reason = fields.Selection([("cancel", "Cancelled"), ("credit", "Fully Credited")])
    residual = fields.Monetary(related="move_id.amount_residual", string="Invoice Balance")
    currency_id = fields.Many2one(related="move_id.currency_id")
    payment_state = fields.Selection(related="move_id.payment_state")

    _one_active = models.UniqueIndex("(charge_id) WHERE active_claim", "This charge already has an invoice.")
    _one_line = models.Constraint("UNIQUE(line_id)", "An invoice line can refer to only one charge.")

    @api.model
    def _require_finance(self, centre):
        centre.ensure_one()
        centre.check_access("read")
        if (not self.env.user.has_group(PREFIX + "accountant")
                or not self.env.user.has_group("account.group_account_invoice")
                or centre.company_id not in self.env.companies or self.env.uid not in centre.sudo().user_ids.ids):
            raise AccessError(_("Daycare Accountant and native Invoicing access at this centre are required."))

    def _release(self, reason):
        if not self or any(not link.active_claim for link in self):
            raise ValidationError(_("This invoice no longer holds these charges."))
        self.sudo().write({"active_claim": False, "release_reason": reason, "released_by": self.env.uid,
                           "released_at": fields.Datetime.now()})
        self.flush_recordset(["active_claim"])
        self.charge_id.sudo().write({"state": "unbilled"})


class Invoice(models.Model):
    _inherit = "account.move"

    daycare_centre_id = fields.Many2one("daycare.centre", readonly=True, index=True, ondelete="restrict", copy=False)
    daycare_sources = fields.One2many("daycare.invoice.source", "move_id", copy=False, readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        # Ordinary invoices cannot be linked by RPC or by default context values.
        prepared = []
        for values in vals_list:
            if values.get("daycare_centre_id") or self.env.context.get("default_daycare_centre_id"):
                raise AccessError(_("Use the daycare billing preview."))
            origin_id = values.get("reversed_entry_id") or self.env.context.get("default_reversed_entry_id")
            if origin_id:
                origin = self.browse(origin_id)
                origin.check_access("read")
                if origin.daycare_centre_id:
                    self.env["daycare.invoice.source"]._require_finance(origin.daycare_centre_id)
                    values = dict(values, daycare_centre_id=origin.daycare_centre_id.id)
            prepared.append(values)
        return super().create(prepared)

    @api.model
    def _daycare_draft(self, charges, journal, invoice_date):
        first = charges[0]
        company = first.company_id
        source = self.env["daycare.invoice.source"]
        source._require_finance(first.centre_id)
        commands = []
        for i, row in enumerate(charges, 1):
            # Cumulative extra increments can differ by one minor currency unit from the unit quote.
            rate = row.rate
            if row.currency_id.compare_amounts(row.quantity * rate, row.amount):
                rate = row.amount / row.quantity
            commands.append(Command.create({
                "sequence": i * 10, "product_id": row.product_id.id,
                "name": f"{row.product_id.name} · {row.registration} · {row.service_date} · {row.source_key}",
                "quantity": row.quantity, "price_unit": rate,
            }))
        model = self.with_context({"allowed_company_ids": [company.id]}).with_company(company)
        move = super(Invoice, model).create([{
            "company_id": company.id, "daycare_centre_id": first.centre_id.id, "move_type": "out_invoice",
            "journal_id": journal.id, "partner_id": first.billing_partner_id.id, "invoice_date": invoice_date,
            "currency_id": first.currency_id.id, "invoice_origin": f"{first.registration} / {first.period_start:%Y-%m}",
            "invoice_line_ids": commands,
        }])
        lines = move.invoice_line_ids.sorted("sequence")
        if len(lines) != len(charges) or move.state != "draft":
            raise ValidationError(_("Could not match the draft lines to the reviewed charges."))
        values = []
        for row, line in zip(charges, lines):
            if (row.state != "unbilled" or row.product_id != line.product_id
                    or row.currency_id.compare_amounts(line.quantity * line.price_unit, row.amount)):
                raise ValidationError(_("Charge changed or price precision is insufficient. Review the draft inputs."))
            values.append({"charge_id": row.id, "move_id": move.id, "line_id": line.id,
                           "registration": row.registration, "payer": row.billing_partner_id.name,
                           "period_start": row.period_start, "period_end": row.period_end})
        source.sudo().with_context({}).create(values)
        self.env["daycare.charge"].browse([c.id for c in charges]).sudo().write({"state": "reserved"})
        return move.with_env(self.env)

    def _check_daycare_lines(self):
        self.ensure_one()
        links = self.daycare_sources
        if set(self.invoice_line_ids.ids) != set(links.line_id.ids) or not links:
            raise ValidationError(_("Restore the original daycare invoice lines before posting."))
        for link in links:
            row, line = link.charge_id, link.line_id
            if (not link.active_claim or row.state != "reserved" or self.partner_id != row.billing_partner_id
                    or self.currency_id != row.currency_id or self.company_id != row.company_id
                    or line.product_id != row.product_id or line.quantity != row.quantity or line.discount
                    or self.currency_id.compare_amounts(line.price_unit * line.quantity, row.amount)):
                raise ValidationError(_("The invoice must match the reserved daycare charges."))

    def write(self, vals):
        if "daycare_centre_id" in vals:
            raise AccessError(_("The daycare centre is fixed at invoice creation."))
        if not ({"state", "move_type", "partner_id", "company_id", "currency_id", "reversed_entry_id"} & vals.keys()):
            return super().write(vals)
        if vals.get("reversed_entry_id"):
            origin = self.browse(vals["reversed_entry_id"])
            origin.check_access("read")
            if origin.daycare_centre_id and any(move.daycare_centre_id != origin.daycare_centre_id for move in self):
                raise AccessError(_("Use the native credit note action on the original daycare invoice."))
        managed = self.filtered("daycare_centre_id")
        if not managed:
            return super().write(vals)
        with self.env.cr.savepoint():
            for move in managed:
                self.env["daycare.invoice.source"]._require_finance(move.daycare_centre_id)
                for key in ("partner_id", "company_id", "currency_id", "reversed_entry_id"):
                    if key in vals and vals[key] != move[key].id:
                        raise ValidationError(_("Daycare billing references cannot be changed."))
                if vals.get("move_type", move.move_type) != move.move_type:
                    raise ValidationError(_("The daycare document type cannot change."))
                state = vals.get("state")
                if not state or state == move.state:
                    continue
                if move.move_type == "out_refund":
                    if move.reversed_entry_id and any(s.release_reason == "credit" for s in move.reversed_entry_id.daycare_sources):
                        raise ValidationError(_("This credit has already released the original charges."))
                    continue
                links = move.daycare_sources
                charges = links.charge_id
                serialize_rows(charges)
                if state == "posted":
                    move._check_daycare_lines()
                    charges.sudo().write({"state": "billed"})
                elif state == "cancel":
                    links._release("cancel")
                elif state == "draft":
                    if move.state == "cancel":
                        if any(c.state != "unbilled" for c in charges):
                            raise ValidationError(_("Another invoice already holds these charges."))
                        links.sudo().write({"active_claim": True, "release_reason": False})
                    elif any(not s.active_claim for s in links) or move.reversal_move_ids.filtered(
                            lambda r: r.state == "posted"):
                        raise ValidationError(_("A credited invoice cannot be reopened."))
                    charges.sudo().write({"state": "reserved"})
            return super().write(vals)

    def action_daycare_release(self):
        self.ensure_one()
        self.check_access("write")
        self.env["daycare.invoice.source"]._require_finance(self.daycare_centre_id)
        with self.env.cr.savepoint():
            links = self.daycare_sources
            serialize_rows(links.charge_id)
            credits = self.reversal_move_ids.filtered(lambda r: r.state == "posted" and r.move_type == "out_refund")
            if (self.move_type != "out_invoice" or self.state != "posted" or self.payment_state != "reversed"
                    or len(credits) != 1 or credits.currency_id != self.currency_id
                    or self.currency_id.compare_amounts(credits.amount_total, self.amount_total)
                    or not self.currency_id.is_zero(credits.amount_residual)):
                raise ValidationError(_("Only a fully reversed and reconciled invoice can be released for rebilling."))
            links._release("credit")
        return True

    @api.ondelete(at_uninstall=False)
    def _retain_daycare(self):
        if self.filtered("daycare_centre_id"):
            raise AccessError(_("Cancel daycare documents to retain their billing history."))

class InvoiceLine(models.Model):
    _inherit = "account.move.line"

    def write(self, vals):
        if {"product_id", "price_unit", "quantity", "discount", "tax_ids", "balance",
                "debit", "credit", "amount_currency", "move_id"} & vals.keys():
            for line in self:
                if line.move_id.daycare_centre_id and line.move_id.state == "posted":
                    raise ValidationError(_("Use a credit note to correct a posted daycare invoice."))
        return super().write(vals)

import logging

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, freeze_time

from .test_billing import BillingFixture
from .test_booking import START


_logger = logging.getLogger(__name__)


@freeze_time("2026-12-29 12:30:00")
class TestInvoices(BillingFixture, TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.accountant.sudo().write({"group_ids": [Command.link(cls.env.ref("account.group_account_invoice").id)]})
        cls.sales = cls.env["account.journal"].search([
            ("company_id", "=", cls.env.company.id), ("type", "=", "sale")], limit=1)
        cls.bank = cls.env["account.journal"].search([
            ("company_id", "=", cls.env.company.id), ("type", "=", "bank")], limit=1)
        cls.assignment.product_id.write({"taxes_id": [Command.clear()]})

    def reviewed(self, **changes):
        values = {"centre_id": self.centre.id, "assignment_id": self.assignment.id, "day": START.date(),
                  "invoice_date": START.date(), "journal_id": self.sales.id}
        wizard = self.preview.create(dict(values, **changes))
        wizard.action_preview()
        return wizard

    def draft(self, wizard):
        action = wizard.action_invoice()
        return self.env["account.move"].with_user(self.accountant).browse(action["res_id"])

    def demo(self):
        with freeze_time(START):
            booking = self.check_in(self.assignment, 480, extra=True)
            self.finish(booking)
        return booking

    def test_t57_extra_source(self):
        self.demo()
        wizard = self.reviewed(include_fees=False)
        self.assertEqual(wizard.charge_ids.kind, "extra")
        move = self.draft(wizard)
        self.assertEqual(move.amount_total, 150)
        self.assertEqual(move.daycare_sources.line_id, move.invoice_line_ids)
        self.assertEqual(move.daycare_sources.charge_id, wizard.charge_ids)
        self.assertEqual(self.reviewed().charge_ids.kind, "monthly")

    def test_t72_monthly_replacement_invoice(self):
        replacement = self.replace(self.assignment, "monthly", 9100)
        wizard = self.reviewed(assignment_id=replacement.id)
        move = self.draft(wizard)
        self.assertEqual(move.amount_total, 8000)
        self.assertFalse(self.reviewed().charge_ids)

    def test_t73_hourly_invoice(self):
        self.assignment.action_archive()
        assignment = self.replace(self.assignment, "hourly", 200)
        with freeze_time(START):
            self.finish(self.check_in(assignment, 65))
        move = self.draft(self.reviewed(assignment_id=assignment.id))
        self.assertEqual(move.invoice_line_ids.quantity, 1.5)
        self.assertEqual(move.amount_total, 300)

    def test_t74_journal_and_native_access(self):
        invalid = self.reviewed(journal_id=self.bank.id)
        with self.assertRaises(ValidationError):
            invalid.action_invoice()
        self.assertEqual(invalid.charge_ids.state, "unbilled")
        self.accountant.sudo().write({"group_ids": [Command.unlink(self.env.ref("account.group_account_invoice").id)]})
        with self.assertRaises(AccessError):
            invalid.action_invoice()

    def test_t75_draft(self):
        self.demo()
        wizard = self.reviewed()
        move = self.draft(wizard)
        self.assertEqual((move.move_type, move.state, move.amount_total), ("out_invoice", "draft", 8150))
        self.assertEqual(move.currency_id.name, "INR")
        self.assertEqual(move.partner_id.name, "Priya Patel")
        self.assertEqual(len(move.daycare_sources), 2)
        self.assertEqual(set(wizard.charge_ids.mapped("state")), {"reserved"})
        with self.assertRaises(ValidationError):
            wizard.action_invoice()
        self.assertFalse(self.reviewed().charge_ids)
        self.assertEqual(self.env["daycare.invoice.source"].search_count([
            ("charge_id", "in", wizard.charge_ids.ids)]), 2)

    def test_t76_post_payment(self):
        self.demo()
        wizard = self.reviewed()
        move = self.draft(wizard)
        move.action_post()
        self.assertEqual(move.state, "posted")
        with self.assertRaises(ValidationError):
            move.invoice_line_ids[0].write({"price_unit": 1})
        self.assertEqual(set(wizard.charge_ids.mapped("state")), {"billed"})
        self.assertEqual((move.amount_tax, move.amount_total, move.amount_residual), (0, 8150, 8150))
        method = self.bank.inbound_payment_method_line_ids.filtered(lambda m: m.code == "manual")[:1]
        method.payment_account_id = self.bank.default_account_id
        register = self.env["account.payment.register"].with_user(self.accountant).with_context(
            active_model="account.move", active_ids=move.ids).create({
                "payment_date": START.date(), "journal_id": self.bank.id,
                "payment_method_line_id": method.id, "currency_id": move.currency_id.id, "amount": 5000})
        payments = register._create_payments()
        self.assertEqual(payments.amount, 5000)
        self.assertEqual(move.amount_residual, 3150)
        self.assertEqual(move.payment_state, "partial")
        self.assertEqual(move.daycare_sources[0].residual, 3150)
        receivable = move.line_ids.filtered(lambda l: l.account_id.account_type == "asset_receivable")
        self.assertTrue(receivable.matched_credit_ids)
        _logger.info("T76 native %s %s | INR total %s tax %s payment %s matched %s residual %s state %s",
                     move.name, move.state, move.amount_total, move.amount_tax, payments.amount,
                     receivable.matched_credit_ids.ids, move.amount_residual, move.payment_state)

    def test_t77_cancel_reset(self):
        wizard = self.reviewed()
        move = self.draft(wizard)
        move.button_cancel()
        self.assertEqual(wizard.charge_ids.state, "unbilled")
        self.assertEqual(move.daycare_sources.release_reason, "cancel")
        move.button_draft()
        self.assertEqual(wizard.charge_ids.state, "reserved")
        move.action_post()
        move.button_draft()
        self.assertEqual(wizard.charge_ids.state, "reserved")
        move.button_cancel()
        other = self.draft(self.reviewed())
        self.assertNotEqual(move.id, other.id)
        with self.assertRaises(ValidationError):
            move.button_draft()
        self.assertEqual(move.state, "cancel")
        self.assertEqual(other.daycare_sources.charge_id.id, move.daycare_sources.charge_id.id)

    def test_t78_price_and_tax(self):
        self.assignment.plan_id.write({"rate": 9000})
        tax = self.env["account.tax"].create({"name": "Daycare test 5%", "amount": 5,
            "amount_type": "percent", "type_tax_use": "sale", "company_id": self.env.company.id})
        self.assignment.product_id.write({"taxes_id": [Command.set(tax.ids)]})
        move = self.draft(self.reviewed())
        self.assertEqual(move.invoice_line_ids.price_unit, 8000)
        self.assertEqual(move.amount_tax, 400)
        self.assertEqual(move.amount_total, 8400)

    def test_t79_credit(self):
        wizard = self.reviewed()
        move = self.draft(wizard)
        move.action_post()
        with self.assertRaises(ValidationError):
            move.action_daycare_release()
        credit = move._reverse_moves([{"date": START.date(), "invoice_date": START.date()}], cancel=True)
        self.assertEqual(credit.reversed_entry_id, move)
        self.assertEqual(credit.daycare_centre_id.id, self.centre.id)
        self.assertEqual(move.payment_state, "reversed")
        self.assertFalse(self.reviewed().charge_ids)
        move.action_daycare_release()
        self.assertEqual(move.daycare_sources.release_reason, "credit")
        self.assertEqual(self.reviewed().charge_ids.ids, wizard.charge_ids.ids)
        with self.assertRaises(ValidationError):
            credit.button_draft()

    def test_t80_access_and_batch(self):
        wizard = self.reviewed(assignment_id=False)
        self.assertEqual(len(wizard.charge_ids), 3)
        action = wizard.action_invoice()
        moves = self.env["account.move"].with_user(self.accountant).search(action["domain"])
        self.assertEqual(len(moves), 3)
        move = moves[0]
        line = move.invoice_line_ids[0]
        self.manager.sudo().write({"group_ids": [Command.link(self.env.ref("account.group_account_invoice").id)]})
        for record in (move, line, move.daycare_sources):
            with self.assertRaises(AccessError):
                record.with_user(self.manager).read(["id", "create_date"])
        self.centre.sudo().write({"user_ids": [Command.unlink(self.accountant.id)]})
        with self.assertRaises(AccessError):
            move.read(["amount_residual"])
        with self.assertRaises(AccessError):
            wizard.action_invoice()

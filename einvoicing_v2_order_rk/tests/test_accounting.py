# -*- coding: utf-8 -*-
from unittest.mock import patch

from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestEinvV2Accounting(TransactionCase):
    """V2 invoices and payments posted to Accounting. Runs on live inside a
    rolled-back transaction: account.move / account.payment numbering comes
    from the journal (no ir.sequence), so nothing is burned."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.api = cls.env["einv.v2.api"]
        cls.config = cls.env["einv.v2.accounting.config"]._setup_defaults()
        company = cls.config.journal_id.company_id
        Journal = cls.env["account.journal"]
        cls.bank = Journal.search([("type", "=", "bank"), ("company_id", "=", company.id),
                                   ("currency_id", "in", (False, company.currency_id.id))], limit=1)
        cls.bank2 = Journal.search([("type", "=", "bank"), ("company_id", "=", company.id),
                                    ("currency_id", "in", (False, company.currency_id.id)),
                                    ("id", "!=", cls.bank.id)], limit=1)
        cls.config.write({"sync_enabled": True, "default_payment_journal_id": False,
                          "payment_journal_ids": [(5, 0, 0), (0, 0, {"method": "bank_transfer",
                                                                     "journal_id": cls.bank.id})]})
        if not cls.config.ar_responsible_ids:
            cls.config.ar_responsible_ids = cls.env.ref("base.user_admin")
        cls.lines = [
            {"product": {"code": "TST-ACC-SUB", "name": "Annual Subscription"}, "quantity": 1,
             "unit_price": 3000, "tax_rate": 5},
            {"product": {"code": "TST-ACC-ONB", "name": "Onboarding"}, "quantity": 2,
             "unit_price": 500, "tax_rate": 5, "discount": 10},
        ]

    def _order(self, number, email="acc-test@v2.example", lines=None):
        self.api.api_upsert_order({"order_number": number, "order_date": "2026-12-08",
                                   "customer": {"name": "Acc Test LLC", "email": email},
                                   "lines": lines or self.lines})
        return self.env["einv.v2.order"].search([("name", "=", number)])

    def _invoice(self, number, order, **extra):
        payload = dict({"invoice_number": number, "order_number": order, "invoice_date": "2026-12-08",
                        "due_date": "2027-01-07", "amount_untaxed": 3900, "amount_tax": 195,
                        "amount_total": 4095}, **extra)
        res = self.api.api_upsert_invoice(payload)
        return self.env["einv.v2.invoice"].search([("name", "=", number)]), res

    # ------------------------------------------------------------ invoices
    def test_invoice_posted_with_platform_number_lines_and_customer(self):
        order = self._order("TEST-ACC-SO-1")
        inv, res = self._invoice("KX-TEST-2026-000901", "TEST-ACC-SO-1")
        move = inv.account_move_id
        self.assertEqual(inv.accounting_state, "synced", inv.accounting_note)
        self.assertEqual(res["invoice"]["accounting"]["state"], "synced")
        self.assertEqual(res["invoice"]["accounting"]["document"], "KX-TEST-2026-000901")
        self.assertEqual(move.state, "posted")
        self.assertEqual(move.move_type, "out_invoice")
        self.assertEqual(move.name, "KX-TEST-2026-000901")
        self.assertEqual(move.journal_id, self.config.journal_id)
        self.assertAlmostEqual(move.amount_untaxed, 3900)
        self.assertAlmostEqual(move.amount_total, 4095)
        self.assertEqual(len(move.invoice_line_ids), 2)
        self.assertEqual(move.invoice_line_ids.tax_ids, self.config._tax_for_rate(5))
        self.assertEqual(move.ref, "TEST-ACC-SO-1")
        self.assertEqual(str(move.invoice_date_due), "2027-01-07")
        self.assertEqual(move.ar_responsible_ids, self.config.ar_responsible_ids)
        self.assertEqual(move.einv_v2_invoice_id, inv)
        # the customer contact was created from the order and linked to it
        self.assertEqual(order.partner_id, move.partner_id)
        self.assertEqual(move.partner_id.email, "acc-test@v2.example")
        # an identical resync changes nothing
        self._invoice("KX-TEST-2026-000901", "TEST-ACC-SO-1")
        self.assertEqual(inv.account_move_id, move)
        self.assertEqual(self.env["account.move"].search_count([("einv_v2_invoice_id", "=", inv.id)]), 1)

    def test_existing_contact_is_reused(self):
        partner = self.env["res.partner"].create({"name": "Known Co", "is_company": True,
                                                  "email": "known@v2.example"})
        self._order("TEST-ACC-SO-2", email=" KNOWN@v2.example ")
        inv, _res = self._invoice("KX-TEST-2026-000902", "TEST-ACC-SO-2")
        self.assertEqual(inv.account_move_id.partner_id, partner)

    def test_own_company_is_never_the_customer(self):
        company = self.config.journal_id.company_id
        staff = self.env["res.partner"].create({"name": "Staff Member", "parent_id": company.partner_id.id,
                                                "email": "staff@kgrn-test.example"})
        self.assertEqual(staff.commercial_partner_id, company.partner_id)
        order = self._order("TEST-ACC-SO-15", email="staff@kgrn-test.example")
        inv, _res = self._invoice("KX-TEST-2026-000915", "TEST-ACC-SO-15")
        partner = inv.account_move_id.partner_id
        self.assertNotEqual(partner.commercial_partner_id, company.partner_id)
        self.assertEqual(partner, order.partner_id)
        self.assertEqual(partner.name, "Acc Test LLC")

    def test_amount_only_invoice_gets_one_line(self):
        self._order("TEST-ACC-SO-3")
        inv, _res = self._invoice("KX-TEST-2026-000903", "TEST-ACC-SO-3",
                                  amount_untaxed=1000, amount_tax=50, amount_total=1050)
        self.assertEqual(inv.accounting_state, "synced", inv.accounting_note)
        self.assertEqual(len(inv.account_move_id.invoice_line_ids), 1)
        self.assertAlmostEqual(inv.account_move_id.amount_total, 1050)

    def test_unmapped_tax_is_an_error_and_leaves_nothing(self):
        lines = [{"product": {"code": "TST-ACC-7", "name": "Odd rate"}, "quantity": 1,
                  "unit_price": 100, "tax_rate": 7}]
        self._order("TEST-ACC-SO-4", lines=lines)
        inv, res = self._invoice("KX-TEST-2026-000904", "TEST-ACC-SO-4",
                                 amount_untaxed=100, amount_tax=7, amount_total=107)
        self.assertTrue(res["created"])  # the platform's data is kept
        self.assertEqual(inv.accounting_state, "error")
        self.assertIn("7", inv.accounting_note)
        self.assertFalse(inv.account_move_id)
        self.assertFalse(self.env["account.move"].search([("name", "=", "KX-TEST-2026-000904")]))
        # map the rate, and the next cron run posts it
        tax7 = self.config._tax_for_rate(5).copy({"name": "TEST 7%", "amount": 7})
        self.config.tax_map_ids = [(0, 0, {"rate": 7, "tax_id": tax7.id})]
        self.env["einv.v2.invoice"]._cron_sync_accounting()
        self.assertEqual(inv.accounting_state, "synced", inv.accounting_note)
        self.assertAlmostEqual(inv.account_move_id.amount_total, 107)

    def test_sync_off_waits_then_backfills(self):
        self.config.sync_enabled = False
        self._order("TEST-ACC-SO-5")
        inv, _res = self._invoice("KX-TEST-2026-000905", "TEST-ACC-SO-5",
                                  payments=[{"reference": "KXP-ACC-5", "method": "bank_transfer"}])
        self.assertEqual(inv.accounting_state, "pending")
        self.assertFalse(inv.account_move_id)
        self.assertEqual(inv.payment_ids.accounting_state, "pending")
        self.config.sync_enabled = True
        self.env["einv.v2.invoice"]._cron_sync_accounting()
        self.assertEqual(inv.accounting_state, "synced")
        self.assertEqual(inv.payment_ids.accounting_state, "synced")
        self.assertIn(inv.account_move_id.payment_state, ("paid", "in_payment"))

    def test_platform_draft_is_not_posted(self):
        self._order("TEST-ACC-SO-6")
        inv, _res = self._invoice("KX-TEST-2026-000906", "TEST-ACC-SO-6", status="draft")
        self.assertEqual(inv.accounting_state, "skipped")
        self.assertFalse(inv.account_move_id)
        self._invoice("KX-TEST-2026-000906", "TEST-ACC-SO-6", status="issued")
        self.assertEqual(inv.accounting_state, "synced")

    def test_changed_invoice_is_reposted_and_rematched(self):
        self._order("TEST-ACC-SO-7")
        inv, _res = self._invoice("KX-TEST-2026-000907", "TEST-ACC-SO-7")
        self.api.api_register_payment({"invoice_number": "KX-TEST-2026-000907", "amount": 1000,
                                       "reference": "KXP-ACC-7", "method": "bank_transfer"})
        move = inv.account_move_id
        self.assertAlmostEqual(move.amount_residual, 3095)
        # the platform re-prices the order and its invoice
        self._order("TEST-ACC-SO-7", lines=[{"product": {"code": "TST-ACC-SUB", "name": "x"}, "quantity": 1,
                                             "unit_price": 2000, "tax_rate": 5}])
        self._invoice("KX-TEST-2026-000907", "TEST-ACC-SO-7",
                      amount_untaxed=2000, amount_tax=100, amount_total=2100)
        self.assertEqual(inv.account_move_id, move)
        self.assertEqual(move.state, "posted")
        self.assertEqual(move.name, "KX-TEST-2026-000907")
        self.assertAlmostEqual(move.amount_total, 2100)
        self.assertAlmostEqual(move.amount_residual, 1100)  # the payment is matched again

    def test_cancelled_invoice_gets_a_credit_note(self):
        self._order("TEST-ACC-SO-8")
        inv, _res = self._invoice("KX-TEST-2026-000908", "TEST-ACC-SO-8")
        self._invoice("KX-TEST-2026-000908", "TEST-ACC-SO-8", status="cancelled")
        credit = inv.account_credit_note_id
        self.assertEqual(credit.move_type, "out_refund")
        self.assertEqual(credit.state, "posted")
        self.assertAlmostEqual(credit.amount_total, 4095)
        self.assertEqual(inv.account_move_id.payment_state, "reversed")
        # resending the cancellation does not post a second one
        self._invoice("KX-TEST-2026-000908", "TEST-ACC-SO-8", status="cancelled")
        self.assertEqual(self.env["account.move"].search_count(
            [("reversed_entry_id", "=", inv.account_move_id.id)]), 1)

    def test_never_pushed_back_to_the_platform(self):
        self._order("TEST-ACC-SO-9")
        inv, _res = self._invoice("KX-TEST-2026-000909", "TEST-ACC-SO-9")
        Move = type(self.env["account.move"])
        with patch.object(Move, "_einv_push_batch", side_effect=AssertionError("pushed")):
            result = inv.account_move_id._einv_push()
        self.assertEqual(result, {"succeeded": 0, "failed": 0, "submitted": 0})

    # ------------------------------------------------------------ payments
    def test_payment_posted_and_matched(self):
        self._order("TEST-ACC-SO-10")
        inv, _res = self._invoice("KX-TEST-2026-000910", "TEST-ACC-SO-10")
        res = self.api.api_register_payment({"invoice_number": "KX-TEST-2026-000910",
                                             "reference": "KXP-ACC-10", "method": "Bank Transfer",
                                             "payment_date": "2026-12-09"})
        pay = inv.payment_ids
        self.assertEqual(pay.accounting_state, "synced", pay.accounting_note)
        self.assertEqual(res["payment"]["accounting"]["state"], "synced")
        acc = pay.account_payment_id
        self.assertEqual(acc.journal_id, self.bank)
        self.assertEqual(acc.payment_type, "inbound")
        self.assertAlmostEqual(acc.amount, 4095)
        self.assertEqual(acc.partner_id, inv.account_move_id.partner_id)
        self.assertEqual(str(acc.date), "2026-12-09")
        self.assertEqual(acc.state, "in_process")
        self.assertIn(inv.account_move_id.payment_state, ("paid", "in_payment"))

    def test_payment_waits_for_a_journal(self):
        self._order("TEST-ACC-SO-11")
        inv, _res = self._invoice("KX-TEST-2026-000911", "TEST-ACC-SO-11")
        self.api.api_register_payment({"invoice_number": "KX-TEST-2026-000911", "amount": 500,
                                       "reference": "KXP-ACC-11", "method": "stripe"})
        pay = inv.payment_ids
        self.assertEqual(pay.accounting_state, "pending")
        self.assertIn("stripe", pay.accounting_note)
        row = self.config.payment_journal_ids.filtered(lambda r: r.method == "stripe")
        self.assertTrue(row, "a new method is listed in the settings")
        self.assertFalse(row.journal_id)
        row.journal_id = self.bank2 or self.bank
        self.config.action_sync_now()
        self.assertEqual(pay.accounting_state, "synced")
        self.assertEqual(pay.account_payment_id.journal_id, self.bank2 or self.bank)
        self.assertAlmostEqual(inv.account_move_id.amount_residual, 3595)

    def test_default_journal_catches_unlisted_methods(self):
        self.config.default_payment_journal_id = self.bank
        self._order("TEST-ACC-SO-12")
        inv, _res = self._invoice("KX-TEST-2026-000912", "TEST-ACC-SO-12",
                                  payments=[{"reference": "KXP-ACC-12", "amount": 95}])
        self.assertEqual(inv.payment_ids.accounting_state, "synced", inv.payment_ids.accounting_note)
        self.assertEqual(inv.payment_ids.account_payment_id.journal_id, self.bank)

    def test_reversal_posts_refund_and_reopens_invoice(self):
        self._order("TEST-ACC-SO-13")
        inv, _res = self._invoice("KX-TEST-2026-000913", "TEST-ACC-SO-13")
        for ref, amount in (("KXP-ACC-13A", 1000), ("KXP-ACC-13B", 3095)):
            self.api.api_register_payment({"invoice_number": "KX-TEST-2026-000913", "amount": amount,
                                           "reference": ref, "method": "bank_transfer"})
        move = inv.account_move_id
        self.assertAlmostEqual(move.amount_residual, 0)
        res = self.api.api_reverse_payment({"invoice_number": "KX-TEST-2026-000913",
                                            "reference": "KXP-ACC-13B", "reason": "chargeback"})
        self.assertEqual(res["reversal"]["accounting"]["state"], "synced")
        rev = inv.payment_ids.filtered("is_reversal")
        self.assertEqual(rev.account_payment_id.payment_type, "outbound")
        self.assertAlmostEqual(rev.account_payment_id.amount, 3095)
        self.assertAlmostEqual(move.amount_residual, 3095)
        self.assertEqual(move.payment_state, "partial")
        # a partial reversal of the first payment
        self.api.api_reverse_payment({"invoice_number": "KX-TEST-2026-000913",
                                      "reference": "KXP-ACC-13A", "amount": 400})
        self.assertAlmostEqual(move.amount_residual, 3495)
        self.assertAlmostEqual(inv.amount_due, move.amount_residual)

    def test_reader_cannot_retry(self):
        self._order("TEST-ACC-SO-14")
        inv, _res = self._invoice("KX-TEST-2026-000914", "TEST-ACC-SO-14")
        reader = self.env["res.users"].create({
            "name": "V2 Reader", "login": "v2_acc_reader",
            "groups_id": [(6, 0, [self.env.ref("einvoicing_v2_order_rk.group_user").id,
                                  self.env.ref("base.group_user").id])]})
        from odoo.exceptions import UserError
        with self.assertRaises(UserError):
            inv.with_user(reader).action_sync_accounting()
        # and can still read where it went, without Accounting rights
        self.assertEqual(inv.with_user(reader).account_move_name, "KX-TEST-2026-000914")

# -*- coding: utf-8 -*-
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged

from ..models.api_service import ApiError


@tagged("post_install", "-at_install")
class TestEinvV2Api(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.api = cls.env["einv.v2.api"]
        cls.order_payload = {
            "order_number": "TEST-V2-SO-0001",
            "order_date": "2026-12-08",
            "currency": "AED",
            "customer": {"name": "Acme Trading LLC", "trn": "100000000000003",
                         "peppol_id": "0235:100000000000003", "email": "ap@acme.example"},
            "lines": [
                {"product": {"code": "TST-SUB", "name": "Annual Subscription", "unit_price": 3000,
                             "tax_rate": 5, "uom": "Year"}, "quantity": 1},
                {"product": {"code": "TST-ONB", "name": "Onboarding"}, "quantity": 2,
                 "unit_price": 500, "tax_rate": 5, "discount": 10},
            ],
        }

    # ------------------------------------------------------------ token
    def test_token(self):
        self.api._ensure_token()
        token = self.api._get_token()
        self.assertGreaterEqual(len(token), 32)
        self.assertTrue(self.api._check_token(token))
        self.assertFalse(self.api._check_token("wrong"))
        self.assertFalse(self.api._check_token(""))
        new = self.api._set_new_token()
        self.assertNotEqual(new, token)
        self.assertFalse(self.api._check_token(token))

    # ------------------------------------------------------------ orders
    def test_order_create_amounts_and_products(self):
        res = self.api.api_upsert_order(self.order_payload)
        self.assertTrue(res["created"])
        self.assertEqual(sorted(res["products_created"]), ["TST-ONB", "TST-SUB"])
        order = self.env["einv.v2.order"].search([("name", "=", "TEST-V2-SO-0001")])
        self.assertEqual(len(order.line_ids), 2)
        # 3000 + 2*500*0.9 = 3900 untaxed, 5% tax = 195, total 4095
        self.assertAlmostEqual(order.amount_untaxed, 3900)
        self.assertAlmostEqual(order.amount_tax, 195)
        self.assertAlmostEqual(order.amount_total, 4095)
        self.assertEqual(order.invoice_status, "not_invoiced")
        self.assertEqual(order.payment_status, "not_paid")
        self.assertEqual(order.customer_trn, "100000000000003")

    def test_order_upsert_reuses_products_and_replaces_lines(self):
        self.api.api_upsert_order(self.order_payload)
        products_before = self.env["einv.v2.product"].search_count([])
        second = dict(self.order_payload, status="completed",
                      lines=[{"product": {"code": "tst-sub ", "name": "Renamed elsewhere"}, "quantity": 2}])
        res = self.api.api_upsert_order(second)
        self.assertFalse(res["created"])
        self.assertEqual(res["products_reused"], ["TST-SUB"])
        self.assertEqual(self.env["einv.v2.product"].search_count([]), products_before)
        order = self.env["einv.v2.order"].search([("name", "=", "TEST-V2-SO-0001")])
        self.assertEqual(len(order.line_ids), 1)
        self.assertEqual(order.status, "completed")
        # repeat keeps the stored product as it was
        self.assertEqual(order.line_ids.product_id.name, "Annual Subscription")
        self.assertAlmostEqual(order.amount_total, 6300)  # 2 x 3000 at the stored price, +5%

    def test_order_without_lines_key_keeps_lines(self):
        self.api.api_upsert_order(self.order_payload)
        self.api.api_upsert_order({"order_number": "TEST-V2-SO-0001", "notes": "header only"})
        order = self.env["einv.v2.order"].search([("name", "=", "TEST-V2-SO-0001")])
        self.assertEqual(len(order.line_ids), 2)
        self.assertEqual(order.notes, "header only")

    def test_product_by_name_when_no_code(self):
        r1 = self.api.api_upsert_products({"products": [{"name": "Custom Service"}]})
        r2 = self.api.api_upsert_products([{"name": "  custom   SERVICE "}])
        self.assertEqual(r1["created"], 1)
        self.assertEqual(r2["reused"], 1)
        self.assertEqual(r1["products"][0]["id"], r2["products"][0]["id"])
        # a code arriving later is taken by the code-less product
        r3 = self.api.api_upsert_products({"code": "CS-1", "name": "Custom Service"})
        self.assertEqual(r3["products"][0]["id"], r1["products"][0]["id"])
        self.assertEqual(r3["products"][0]["code"], "CS-1")

    # ------------------------------------------------------- invoices
    def test_invoice_payment_flow(self):
        self.api.api_upsert_order(self.order_payload)
        res = self.api.api_upsert_invoice({
            "invoice_number": "TEST-V2-INV-0001", "order_number": "TEST-V2-SO-0001",
            "invoice_date": "2026-12-08", "due_date": "2027-01-07",
            "amount_untaxed": 3900, "amount_tax": 195, "amount_total": 4095,
        })
        self.assertTrue(res["created"])
        self.assertEqual(res["order"]["invoice_status"], "invoiced")
        self.assertEqual(res["order"]["payment_status"], "not_paid")

        part = self.api.api_register_payment({"invoice_number": "TEST-V2-INV-0001", "amount": 1000,
                                              "reference": "PAY-1", "payment_date": "2026-12-09"})
        self.assertTrue(part["payment"]["created"])
        self.assertEqual(part["invoice"]["payment_state"], "partial")
        self.assertEqual(part["order"]["payment_status"], "partial")
        self.assertAlmostEqual(part["invoice"]["amount_due"], 3095)

        dup = self.api.api_register_payment({"invoice_number": "TEST-V2-INV-0001", "amount": 1000,
                                             "reference": "PAY-1"})
        self.assertTrue(dup["payment"]["duplicate"])
        self.assertAlmostEqual(dup["invoice"]["amount_paid"], 1000)

        full = self.api.api_register_payment({"invoice_number": "TEST-V2-INV-0001", "reference": "PAY-2"})
        self.assertAlmostEqual(full["payment"]["amount"], 3095)  # no amount = pay the rest
        self.assertEqual(full["invoice"]["payment_state"], "paid")
        self.assertEqual(full["order"]["payment_status"], "paid")
        self.assertAlmostEqual(full["order"]["amount_due"], 0)

        again = self.api.api_register_payment({"invoice_number": "TEST-V2-INV-0001"})
        self.assertTrue(again["payment"]["already_paid"])

    def test_invoice_with_inline_payment_and_partial_invoicing(self):
        self.api.api_upsert_order(self.order_payload)
        res = self.api.api_upsert_invoice({
            "invoice_number": "TEST-V2-INV-0002", "order_number": "TEST-V2-SO-0001",
            "amount_total": 2000, "payments": [{"reference": "P-INLINE"}],
        })
        self.assertEqual(res["order"]["invoice_status"], "partial")
        self.assertEqual(res["invoice"]["payment_state"], "paid")
        self.assertEqual(res["order"]["payment_status"], "paid")  # what is invoiced is paid

    def test_cancelled_invoice_drops_out(self):
        self.api.api_upsert_order(self.order_payload)
        self.api.api_upsert_invoice({"invoice_number": "TEST-V2-INV-0003",
                                     "order_number": "TEST-V2-SO-0001", "amount_total": 4095})
        res = self.api.api_upsert_invoice({"invoice_number": "TEST-V2-INV-0003", "status": "cancelled",
                                           "order_number": "TEST-V2-SO-0001", "amount_total": 4095})
        self.assertEqual(res["order"]["invoice_status"], "not_invoiced")
        with self.assertRaises(ApiError) as err:
            self.api.api_register_payment({"invoice_number": "TEST-V2-INV-0003"})
        self.assertEqual(err.exception.status, 409)

    # ---------------------------------------------------------- errors
    def test_errors(self):
        cases = [
            (lambda: self.api.api_upsert_order({}), 422),
            (lambda: self.api.api_upsert_order({"order_number": "X", "currency": "ZZZ"}), 422),
            (lambda: self.api.api_upsert_order({"order_number": "X", "order_date": "08/12/2026"}), 422),
            (lambda: self.api.api_upsert_order({"order_number": "X", "status": "shipped"}), 422),
            (lambda: self.api.api_upsert_order({"order_number": "X", "lines": [{"quantity": "two",
                                                "product": {"code": "A"}}]}), 422),
            (lambda: self.api.api_upsert_order({"order_number": "X", "lines": [{"product": {}}]}), 422),
            (lambda: self.api.api_upsert_order(["not", "an", "object"]), 400),
            (lambda: self.api.api_upsert_invoice({"invoice_number": "I", "order_number": "NOPE"}), 404),
            (lambda: self.api.api_register_payment({"invoice_number": "NOPE"}), 404),
            (lambda: self.api.api_get_order("NOPE"), 404),
        ]
        for call, status in cases:
            with self.assertRaises(ApiError) as err:
                call()
            self.assertEqual(err.exception.status, status, err.exception.message)

    def test_invoice_cannot_move_between_orders(self):
        self.api.api_upsert_order(self.order_payload)
        self.api.api_upsert_order({"order_number": "TEST-V2-SO-0002"})
        self.api.api_upsert_invoice({"invoice_number": "TEST-V2-INV-0004", "order_number": "TEST-V2-SO-0001"})
        with self.assertRaises(ApiError) as err:
            self.api.api_upsert_invoice({"invoice_number": "TEST-V2-INV-0004", "order_number": "TEST-V2-SO-0002"})
        self.assertEqual(err.exception.status, 409)

    # ---------------------------------------------------------- read-only
    def test_users_cannot_write(self):
        self.api.api_upsert_order(self.order_payload)
        user = self.env["res.users"].create({
            "name": "V2 Reader", "login": "v2_reader_test",
            "groups_id": [(6, 0, [self.env.ref("base.group_user").id,
                                  self.env.ref("einvoicing_v2_order_rk.group_admin").id])],
        })
        order = self.env["einv.v2.order"].with_user(user).search([("name", "=", "TEST-V2-SO-0001")])
        self.assertTrue(order)  # can read
        with self.assertRaises(AccessError):
            order.write({"notes": "edited"})
        with self.assertRaises(AccessError):
            self.env["einv.v2.product"].with_user(user).create({"name": "x"})
        with self.assertRaises(AccessError):
            order.unlink()


@tagged("post_install", "-at_install")
class TestEinvV2Aml(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.api = cls.env["einv.v2.api"]
        cls.api.api_upsert_order({
            "order_number": "TEST-V2-AML-0001",
            "customer": {"name": "AML Test Customer LLC", "email": "aml-test@example.invalid",
                         "phone": "+971500000001", "address": "Dubai"},
            "lines": [{"product": {"code": "TST-AML", "name": "AML Test"}, "unit_price": 100}],
        })
        cls.order = cls.env["einv.v2.order"].search([("name", "=", "TEST-V2-AML-0001")])
        cls.review = cls.order.aml_review_id
        cls.v2_admin = cls.env["res.users"].create({
            "name": "V2 Admin", "login": "v2_admin_aml_test",
            "groups_id": [(6, 0, [cls.env.ref("base.group_user").id,
                                  cls.env.ref("einvoicing_v2_order_rk.group_admin").id])]})
        cls.v2_reader = cls.env["res.users"].create({
            "name": "V2 Reader", "login": "v2_reader_aml_test",
            "groups_id": [(6, 0, [cls.env.ref("base.group_user").id,
                                  cls.env.ref("einvoicing_v2_order_rk.group_user").id])]})

    def test_new_order_creates_one_review(self):
        self.assertTrue(self.review)
        self.assertEqual(self.review.state, "pending")
        self.assertTrue(self.review.name.startswith("V2AML"))
        # an update of the same order does not add another
        self.api.api_upsert_order({"order_number": "TEST-V2-AML-0001", "notes": "x"})
        self.assertEqual(self.env["einv.v2.aml.request"].search_count([("order_id", "=", self.order.id)]), 1)
        self.assertEqual(self.api.api_get_order("TEST-V2-AML-0001")["order"]["aml_review"]["state"], "pending")

    def test_accept_opens_new_aml_case(self):
        # Mock the AML reference sequence: it is a Postgres sequence, so a real
        # draw would burn a live AML number even though the test rolls back.
        Sequence = type(self.env["ir.sequence"])
        real = Sequence.next_by_code

        def fake(seq_self, code, *args, **kwargs):
            return "TEST-AML-0001" if code == "aml.request" else real(seq_self, code, *args, **kwargs)

        with patch.object(Sequence, "next_by_code", fake):
            self.review.with_user(self.v2_admin).action_accept()
        self.assertEqual(self.review.state, "accepted")
        aml = self.review.aml_request_id
        self.assertTrue(aml)
        self.assertEqual(aml.state, "new")
        self.assertEqual(aml.name, "TEST-AML-0001")
        self.assertTrue(aml.deadline)
        self.assertEqual(aml.kyc_type, "entity")
        self.assertEqual(aml.einv_v2_order_id, self.order)
        self.assertEqual(aml.ent_entity_name, "AML Test Customer LLC")
        self.assertEqual(aml.ent_contact_email, "aml-test@example.invalid")
        self.assertEqual(len(aml.document_ids if "document_ids" in aml._fields else
                             self.env["aml.request.document"].search([("request_id", "=", aml.id)])), 15)
        self.assertEqual(self.review.decided_by, self.v2_admin)
        self.assertEqual(self.order.aml_review_state, "accepted")
        # no contact had this email, so a company contact was created and linked
        partner = aml.partner_id
        self.assertTrue(partner)
        self.assertEqual(partner.name, "AML Test Customer LLC")
        self.assertEqual(partner.email, "aml-test@example.invalid")
        self.assertTrue(partner.is_company)
        self.assertEqual(self.order.partner_id, partner)
        self.assertEqual(self.review.partner_id, partner)
        with self.assertRaises(UserError):
            self.review.with_user(self.v2_admin).action_accept()  # only once

    def _accept(self, review):
        Sequence = type(self.env["ir.sequence"])
        real = Sequence.next_by_code

        def fake(seq_self, code, *args, **kwargs):
            return "TEST-AML-0002" if code == "aml.request" else real(seq_self, code, *args, **kwargs)

        with patch.object(Sequence, "next_by_code", fake):
            review.with_user(self.v2_admin).action_accept()
        return review.aml_request_id

    def _new_review(self, number, customer):
        self.api.api_upsert_order({"order_number": number, "customer": customer,
                                   "lines": [{"product": {"code": "TST-AML", "name": "AML Test"}, "unit_price": 1}]})
        return self.env["einv.v2.order"].search([("name", "=", number)]).aml_review_id

    def test_accept_links_existing_customer_by_email(self):
        company = self.env["res.partner"].create({"name": "Existing Co LLC", "is_company": True})
        person = self.env["res.partner"].create({"name": "Jane", "parent_id": company.id,
                                                 "email": "Jane.Doe@Existing.example"})
        count = self.env["res.partner"].search_count([])
        review = self._new_review("TEST-V2-AML-0002", {"name": "Existing Co (typed differently)",
                                                       "email": "  jane.doe@existing.example "})
        aml = self._accept(review)
        self.assertEqual(aml.partner_id, company)  # the person's company, not the person
        self.assertEqual(review.order_id.partner_id, company)
        self.assertEqual(self.env["res.partner"].search_count([]), count)  # nothing created
        self.assertTrue(person)

    def test_accept_email_beats_trn(self):
        self.env["res.partner"].create({"name": "TRN Holder", "is_company": True, "vat": "100999999900003"})
        review = self._new_review("TEST-V2-AML-0003", {"name": "Fresh Co", "trn": "100999999900003",
                                                       "email": "fresh@nowhere.example"})
        aml = self._accept(review)
        # an email was given and matched nobody: a new contact, not the TRN holder
        self.assertEqual(aml.partner_id.name, "Fresh Co")
        self.assertEqual(aml.partner_id.vat, "100999999900003")

    def test_accept_trn_when_no_email(self):
        holder = self.env["res.partner"].create({"name": "TRN Holder", "is_company": True, "vat": "100888888800003"})
        review = self._new_review("TEST-V2-AML-0004", {"name": "No Email Co", "trn": "100888888800003"})
        self.assertEqual(self._accept(review).partner_id, holder)

    def test_bypass_needs_reason(self):
        with self.assertRaises(UserError):
            self.review.with_user(self.v2_admin)._bypass("  ")
        wizard = self.env["einv.v2.aml.bypass.wizard"].with_user(self.v2_admin).create(
            {"request_id": self.review.id, "reason": "Existing client, KYC on file"})
        wizard.action_confirm()
        self.assertEqual(self.review.state, "bypassed")
        self.assertEqual(self.review.bypass_reason, "Existing client, KYC on file")
        self.assertFalse(self.review.aml_request_id)
        with self.assertRaises(UserError):
            self.review.with_user(self.v2_admin).action_accept()

    def test_reader_cannot_decide(self):
        self.assertFalse(self.review.with_user(self.v2_reader).can_decide)
        with self.assertRaises(UserError):
            self.review.with_user(self.v2_reader).action_accept()
        with self.assertRaises(UserError):
            self.review.with_user(self.v2_reader).action_open_bypass()


@tagged("post_install", "-at_install")
class TestEinvV2Kinds(TransactionCase):
    """Renewals, packs, upgrades, migrations and payment reversals."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.api = cls.env["einv.v2.api"]
        cls.lines = [{"product": {"code": "TST-SUB", "name": "Annual Subscription"},
                      "quantity": 1, "unit_price": 1000, "tax_rate": 5}]
        cls.api.api_upsert_order({"order_number": "TEST-K-ONB", "group_id": "GRP-1",
                                  "subscription_id": "SUB-1", "lines": cls.lines})

    def _order(self, number):
        return self.env["einv.v2.order"].search([("name", "=", number)])

    def test_kinds_and_aml(self):
        onb = self._order("TEST-K-ONB")
        self.assertEqual(onb.kind, "onboarding")
        self.assertTrue(onb.aml_review_id)
        ren = self.api.api_upsert_order({
            "order_number": "TEST-K-REN", "group_id": "GRP-1", "subscription_id": "SUB-1",
            "related_order_number": "TEST-K-ONB", "period_start": "2027-01-01", "period_end": "2027-12-31",
            "lines": self.lines}, kind="renewal")["order"]
        self.assertEqual(ren["kind"], "renewal")
        self.assertEqual(ren["related_order_number"], "TEST-K-ONB")
        self.assertFalse(ren["aml_review"]["required"])
        renewal = self._order("TEST-K-REN")
        self.assertFalse(renewal.aml_review_id)
        self.assertEqual(renewal.related_order_id, onb)
        self.assertIn(renewal, onb.follow_on_order_ids)
        self.assertEqual(str(renewal.period_end), "2027-12-31")
        self.api.api_upsert_order({"order_number": "TEST-K-PACK", "lines": self.lines}, kind="pack")
        self.assertFalse(self._order("TEST-K-PACK").aml_review_id)
        self.api.api_upsert_order({"order_number": "TEST-K-MIG", "lines": self.lines}, kind="migration")
        self.assertTrue(self._order("TEST-K-MIG").aml_review_id)  # first V2 purchase
        up = self.api.api_upsert_order({"order_number": "TEST-K-UP", "lines": self.lines,
                                        "upgrade": {"entity": "ENT-9", "from_plan": "starter", "to_plan": "growth"}},
                                       kind="upgrade")["order"]
        self.assertEqual(up["upgrade"], {"entity": "ENT-9", "from_plan": "starter", "to_plan": "growth"})
        self.assertFalse(self._order("TEST-K-UP").aml_review_id)
        # /orders with kind in the body works the same
        self.api.api_upsert_order({"order_number": "TEST-K-REN2", "kind": "renewal"})
        self.assertEqual(self._order("TEST-K-REN2").kind, "renewal")

    def test_kind_guards(self):
        cases = [
            (lambda: self.api.api_upsert_order({"order_number": "TEST-K-ONB"}, kind="renewal"), 409),
            (lambda: self.api.api_upsert_order({"order_number": "TEST-K-X", "kind": "pack"}, kind="renewal"), 422),
            (lambda: self.api.api_upsert_order({"order_number": "TEST-K-X", "kind": "refund"}), 422),
            (lambda: self.api.api_upsert_order({"order_number": "TEST-K-X"}, kind="upgrade"), 422),
            (lambda: self.api.api_upsert_order({"order_number": "TEST-K-X", "period_start": "2027-02-01",
                                                "period_end": "2027-01-01"}, kind="renewal"), 422),
            (lambda: self.api.api_upsert_order({"order_number": "TEST-K-X",
                                                "related_order_number": "TEST-K-X"}, kind="renewal"), 422),
        ]
        for call, status in cases:
            with self.assertRaises(ApiError) as err:
                call()
            self.assertEqual(err.exception.status, status, err.exception.message)

    def test_follow_on_sent_before_its_parent_is_linked_later(self):
        self.api.api_upsert_order({"order_number": "TEST-K-REN-EARLY", "related_order_number": "TEST-K-ONB-LATE"},
                                  kind="renewal")
        early = self._order("TEST-K-REN-EARLY")
        self.assertFalse(early.related_order_id)
        self.assertEqual(early.related_order_ref, "TEST-K-ONB-LATE")
        self.api.api_upsert_order({"order_number": "TEST-K-ONB-LATE"})
        self.assertEqual(early.related_order_id, self._order("TEST-K-ONB-LATE"))

    def test_renewal_invoice_partial_payment_reversal_and_void(self):
        self.api.api_upsert_order({"order_number": "TEST-K-REN", "lines": self.lines}, kind="renewal")
        self.api.api_upsert_invoice({"invoice_number": "TEST-K-INV-REN", "order_number": "TEST-K-REN",
                                     "amount_untaxed": 1000, "amount_tax": 50, "amount_total": 1050})
        part = self.api.api_register_payment({"invoice_number": "TEST-K-INV-REN", "amount": 400,
                                              "reference": "KXP-1"})
        self.assertEqual(part["order"]["payment_status"], "partial")
        full = self.api.api_register_payment({"invoice_number": "TEST-K-INV-REN", "reference": "KXP-2"})
        self.assertEqual(full["invoice"]["payment_state"], "paid")
        # reverse the second payment: due goes back up, nothing is deleted
        rev = self.api.api_reverse_payment({"invoice_number": "TEST-K-INV-REN", "reference": "KXP-2",
                                            "reason": "Card chargeback"})
        self.assertTrue(rev["reversal"]["created"])
        self.assertTrue(rev["reversal"]["is_reversal"])
        self.assertEqual(rev["reversal"]["reverses"], "KXP-2")
        self.assertAlmostEqual(rev["reversal"]["amount"], -650)
        self.assertEqual(rev["invoice"]["payment_state"], "partial")
        self.assertAlmostEqual(rev["invoice"]["amount_due"], 650)
        self.assertEqual(rev["order"]["payment_status"], "partial")
        original = self.env["einv.v2.payment"].search([("reference", "=", "KXP-2")])
        self.assertTrue(original.reversed)
        again = self.api.api_reverse_payment({"invoice_number": "TEST-K-INV-REN", "reference": "KXP-2"})
        self.assertTrue(again["reversal"]["duplicate"])
        self.assertAlmostEqual(again["invoice"]["amount_due"], 650)
        for bad, status in (({"invoice_number": "TEST-K-INV-REN", "reference": "KXP-404"}, 404),
                            ({"invoice_number": "TEST-K-INV-REN", "reference": "KXP-1", "amount": 401}, 422),
                            ({"invoice_number": "TEST-K-INV-REN"}, 422)):
            with self.assertRaises(ApiError) as err:
                self.api.api_reverse_payment(bad)
            self.assertEqual(err.exception.status, status)
        # partial reversal of the first payment
        self.api.api_reverse_payment({"invoice_number": "TEST-K-INV-REN", "reference": "KXP-1", "amount": 100})
        inv = self.env["einv.v2.invoice"].search([("name", "=", "TEST-K-INV-REN")])
        self.assertAlmostEqual(inv.amount_paid, 300)
        # void the invoice: it drops out of the order totals
        self.api.api_upsert_invoice({"invoice_number": "TEST-K-INV-REN", "order_number": "TEST-K-REN",
                                     "status": "cancelled", "amount_total": 1050})
        self.assertEqual(self._order("TEST-K-REN").invoice_status, "not_invoiced")

    def test_void_each_kind_and_identical_resync(self):
        for kind in ("renewal", "pack", "upgrade", "migration"):
            number = "TEST-K-VOID-%s" % kind
            payload = {"order_number": number, "lines": self.lines}
            if kind == "upgrade":
                payload["upgrade"] = {"entity": "E", "from_plan": "a", "to_plan": "b"}
            self.api.api_upsert_order(payload, kind=kind)
            inv = {"invoice_number": number + "-INV", "order_number": number, "amount_total": 1050}
            self.api.api_upsert_invoice(inv)
            res = self.api.api_upsert_invoice(dict(inv, status="cancelled"))
            self.assertEqual(res["order"]["invoice_status"], "not_invoiced", kind)
        # a second identical sync changes nothing
        payload = {"order_number": "TEST-K-SAME", "lines": self.lines, "period_end": "2027-12-31"}
        self.api.api_upsert_order(payload, kind="pack")
        self.api.api_upsert_invoice({"invoice_number": "TEST-K-SAME-INV", "order_number": "TEST-K-SAME",
                                     "amount_total": 1050})
        self.api.api_register_payment({"invoice_number": "TEST-K-SAME-INV", "reference": "KXP-S"})
        before = (self.env["einv.v2.order"].search_count([]), self.env["einv.v2.invoice"].search_count([]),
                  self.env["einv.v2.payment"].search_count([]), self.env["einv.v2.product"].search_count([]))
        second = self.api.api_upsert_order(payload, kind="pack")
        self.api.api_upsert_invoice({"invoice_number": "TEST-K-SAME-INV", "order_number": "TEST-K-SAME",
                                     "amount_total": 1050})
        dup = self.api.api_register_payment({"invoice_number": "TEST-K-SAME-INV", "reference": "KXP-S"})
        after = (self.env["einv.v2.order"].search_count([]), self.env["einv.v2.invoice"].search_count([]),
                 self.env["einv.v2.payment"].search_count([]), self.env["einv.v2.product"].search_count([]))
        self.assertEqual(before, after)
        self.assertFalse(second["created"])
        self.assertTrue(dup["payment"]["duplicate"])
        self.assertEqual(self._order("TEST-K-SAME").payment_status, "paid")

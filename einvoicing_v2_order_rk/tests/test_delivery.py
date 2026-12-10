# -*- coding: utf-8 -*-
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged

from ..models.api_service import ApiError


@tagged("post_install", "-at_install")
class TestEinvV2Delivery(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.api = cls.env["einv.v2.api"]
        cls.api.api_upsert_order({
            "order_number": "TEST-DLV-SO-0001", "currency": "AED",
            "customer": {"name": "Delivery Test Group"},
            "lines": [{"product": {"code": "gap-assessment", "name": "Gap Assessment"}, "unit_price": 2000,
                       "tax_rate": 5},
                      {"product": {"code": "connector-zoho", "name": "Zoho Connector"}, "unit_price": 5000,
                       "tax_rate": 5}],
        })
        cls.api.api_upsert_invoice({"invoice_number": "TEST-DLV-INV-0001", "order_number": "TEST-DLV-SO-0001",
                                    "amount_untaxed": 7000, "amount_tax": 350})
        cls.api.api_upsert_order({"order_number": "TEST-DLV-SO-0002", "customer": {"name": "Other"},
                                  "lines": [{"product": {"code": "x-other", "name": "Other"}, "unit_price": 1}]})
        cls.entity = {
            "legal_name": "Delivery Test Entity LLC", "trn": "100000000000099",
            "peppol_id": "0235:1000000000", "trade_licence": "TL-1234",
            "nature_of_business": "Trading", "address": {"line1": "Office 1", "city": "Dubai", "country": "AE"},
            "contact": {"name": "Jane Doe", "designation": "CFO", "email": "jane@example.invalid",
                        "phone": "+971500000000"},
            "emaratax_email": "tax@example.invalid", "plan": "growth",
        }
        cls.gap_payload = {
            "reference": "GAP-2026-000001", "status": "sold",
            "order_number": "TEST-DLV-SO-0001", "invoice_number": "TEST-DLV-INV-0001",
            "application_reference": "APP-2026-000001", "group_id": "grp_1", "subscription_id": "sub_1",
            "entity": cls.entity,
            "service": {"code": "gap-assessment", "name": "Gap Assessment", "quantity": 1,
                        "unit_price": 2000, "tax_rate": 5},
        }
        cls.prj_payload = dict(cls.gap_payload, reference="PRJ-2026-000001",
                               service={"code": "connector-zoho", "name": "Zoho Connector",
                                        "unit_price": 5000, "tax_rate": 5, "tax_amount": 250},
                               erp={"system": "zoho", "version": None, "hosting": None,
                                    "technical_contact": {"name": None, "email": None, "phone": None}})
        cls.consultant = cls.env["res.users"].create({
            "name": "V2 Consultant", "login": "v2_consultant_dlv_test",
            "groups_id": [(6, 0, [cls.env.ref("base.group_user").id,
                                  cls.env.ref("einvoicing_v2_order_rk.group_user").id])]})

    def test_gap_create(self):
        res = self.api.api_upsert_gap_assessment(self.gap_payload)
        self.assertTrue(res["created"])
        gap = self.env["einv.v2.gap.assessment"].search([("name", "=", "GAP-2026-000001")])
        self.assertEqual(gap.entity_legal_name, "Delivery Test Entity LLC")
        self.assertEqual(gap.entity_address, "Office 1\nDubai\nAE")
        self.assertEqual(gap.contact_designation, "CFO")
        self.assertEqual(gap.order_id.name, "TEST-DLV-SO-0001")
        self.assertEqual(gap.invoice_id.name, "TEST-DLV-INV-0001")
        # the service's own price and VAT, not the invoice total
        self.assertAlmostEqual(gap.service_subtotal, 2000)
        self.assertAlmostEqual(gap.service_tax_amount, 100)
        self.assertAlmostEqual(gap.service_total, 2100)
        self.assertEqual(gap.stage_id.code, "new")
        self.assertEqual(res["gap_assessment"]["delivery_status"], "new")
        self.assertEqual(self.env["einv.v2.order"].search([("name", "=", "TEST-DLV-SO-0001")]).gap_assessment_count, 1)

    def test_resync_never_touches_delivery(self):
        self.api.api_upsert_project(self.prj_payload)
        prj = self.env["einv.v2.project"].search([("name", "=", "PRJ-2026-000001")])
        live = self.env.ref("einvoicing_v2_order_rk.stage_prj_live")
        prj.with_user(self.consultant).write({
            "stage_id": live.id, "consultant_id": self.consultant.id, "delivery_notes": "<p>went live</p>",
            "erp_version": "Zoho Books 2026", "erp_hosting": "Cloud", "erp_contact_name": "IT Person"})
        self.assertTrue(prj.completed_date)  # set by moving to a delivered stage
        # the middleware resends the whole record with changed commercial facts,
        # empty ERP details and even a stray delivery_status: delivery stays as is
        changed = dict(self.prj_payload, delivery_status="new",
                       entity=dict(self.entity, legal_name="Renamed Entity LLC", plan="enterprise"),
                       erp={"system": "zoho", "version": "", "hosting": "On-prem",
                            "technical_contact": {"name": "", "email": "it@example.invalid"}})
        res = self.api.api_upsert_project(changed)
        self.assertFalse(res["created"])
        self.assertEqual(prj.entity_legal_name, "Renamed Entity LLC")
        self.assertEqual(prj.plan, "enterprise")
        self.assertEqual(prj.stage_id, live)
        self.assertEqual(prj.consultant_id, self.consultant)
        self.assertEqual(prj.delivery_notes, "<p>went live</p>")
        self.assertEqual(prj.erp_version, "Zoho Books 2026")
        self.assertEqual(prj.erp_hosting, "Cloud")       # typed value beats the payload
        self.assertEqual(prj.erp_contact_name, "IT Person")
        self.assertEqual(prj.erp_contact_email, "it@example.invalid")  # blank was filled
        self.assertEqual(res["project"]["delivery_status"], "live")

    def test_cancel_keeps_delivery(self):
        self.api.api_upsert_gap_assessment(self.gap_payload)
        gap = self.env["einv.v2.gap.assessment"].search([("name", "=", "GAP-2026-000001")])
        stage = self.env.ref("einvoicing_v2_order_rk.stage_gap_in_progress")
        gap.with_user(self.consultant).write({"stage_id": stage.id})
        self.api.api_upsert_gap_assessment(dict(self.gap_payload, status="cancelled"))
        self.assertEqual(gap.status, "cancelled")
        self.assertTrue(gap.cancelled_at)
        self.assertEqual(gap.stage_id, stage)
        self.api.api_upsert_gap_assessment(self.gap_payload)  # sale reinstated
        self.assertEqual(gap.status, "sold")
        self.assertFalse(gap.cancelled_at)

    def test_ordering_and_validation(self):
        with self.assertRaises(ApiError) as e:
            self.api.api_upsert_gap_assessment(dict(self.gap_payload, order_number="NOPE"))
        self.assertEqual(e.exception.status, 404)
        with self.assertRaises(ApiError) as e:
            self.api.api_upsert_gap_assessment(dict(self.gap_payload, invoice_number="NOPE"))
        self.assertEqual(e.exception.status, 404)
        with self.assertRaises(ApiError) as e:  # invoice of another order
            self.api.api_upsert_gap_assessment(dict(self.gap_payload, order_number="TEST-DLV-SO-0002"))
        self.assertEqual(e.exception.status, 409)
        with self.assertRaises(ApiError) as e:  # a project reference on the gap endpoint
            self.api.api_upsert_gap_assessment(dict(self.gap_payload, reference="PRJ-2026-000009"))
        self.assertEqual(e.exception.status, 422)
        with self.assertRaises(ApiError) as e:
            self.api.api_upsert_project(dict(self.prj_payload, erp={"system": "sap"}))
        self.assertEqual(e.exception.status, 422)
        with self.assertRaises(ApiError) as e:
            self.api.api_upsert_project(dict(self.prj_payload, erp=None))
        self.assertEqual(e.exception.status, 422)
        with self.assertRaises(ApiError) as e:
            self.api.api_upsert_gap_assessment(dict(self.gap_payload, entity={"trn": "1"}))
        self.assertEqual(e.exception.status, 422)
        with self.assertRaises(ApiError) as e:
            self.api.api_upsert_gap_assessment(dict(self.gap_payload, status="delivered"))
        self.assertEqual(e.exception.status, 422)
        with self.assertRaises(ApiError) as e:
            self.api.api_get_delivery("project", "PRJ-2026-404404")
        self.assertEqual(e.exception.status, 404)

    def test_users_edit_delivery_only(self):
        self.api.api_upsert_gap_assessment(self.gap_payload)
        gap = self.env["einv.v2.gap.assessment"].with_user(self.consultant).search(
            [("name", "=", "GAP-2026-000001")])
        gap.write({"consultant_id": self.consultant.id, "target_date": "2027-01-31"})
        with self.assertRaises(UserError):
            gap.write({"entity_legal_name": "edited"})
        with self.assertRaises(UserError):
            gap.write({"status": "cancelled"})
        with self.assertRaises(AccessError):
            gap.unlink()
        with self.assertRaises(AccessError):
            self.env["einv.v2.gap.assessment"].with_user(self.consultant).create(
                {"name": "GAP-2026-999999", "entity_legal_name": "x"})

    def test_get_round_trip(self):
        self.api.api_upsert_project(self.prj_payload)
        data = self.api.api_get_delivery("project", "PRJ-2026-000001")["project"]
        self.assertEqual(data["erp"]["system"], "zoho")
        self.assertAlmostEqual(data["service"]["tax_amount"], 250)
        self.assertEqual(data["entity"]["contact"]["name"], "Jane Doe")
        self.assertEqual(data["delivery"]["status"], "new")

    # ------------------------------------------------------- notifications
    def _mails(self):
        return self.env["mail.mail"].search([("subject", "ilike", "GAP-2026-000001")])

    def test_notify_only_on_create(self):
        config = self.env.ref("einvoicing_v2_order_rk.notify_config_main")
        self.consultant.email = "consultant@example.invalid"
        config.write({"gap_user_ids": [(6, 0, self.consultant.ids)], "project_user_ids": [(5,)],
                      "send_email": True, "send_inbox": True})
        self.api.api_upsert_gap_assessment(self.gap_payload)
        mails = self._mails()
        self.assertEqual(len(mails), 1)
        self.assertIn("consultant@example.invalid", mails.email_to)
        self.assertIn("Delivery Test Entity LLC", mails.subject)
        gap = self.env["einv.v2.gap.assessment"].search([("name", "=", "GAP-2026-000001")])
        self.assertTrue(gap.message_ids.filtered(lambda m: "notification sent to" in (m.body or "")))
        # a resync is not announced again
        self.api.api_upsert_gap_assessment(dict(self.gap_payload, entity=dict(self.entity, plan="x")))
        self.assertEqual(len(self._mails()), 1)
        # projects go to their own (empty) list
        self.api.api_upsert_project(self.prj_payload)
        self.assertFalse(self.env["mail.mail"].search([("subject", "ilike", "PRJ-2026-000001")]))

    def test_notify_email_off(self):
        config = self.env.ref("einvoicing_v2_order_rk.notify_config_main")
        self.consultant.email = "consultant@example.invalid"
        config.write({"gap_user_ids": [(6, 0, self.consultant.ids)], "send_email": False})
        self.api.api_upsert_gap_assessment(self.gap_payload)
        self.assertFalse(self._mails())


@tagged("post_install", "-at_install")
class TestEinvV2Dashboard(TransactionCase):

    def test_dashboard_every_period_and_kind(self):
        api = self.env["einv.v2.api"]
        api.api_upsert_order({"order_number": "TEST-DSH-SO-1", "order_date": "2026-12-01", "currency": "AED",
                              "customer": {"name": "Dash Customer"},
                              "lines": [{"product": {"code": "TST-DSH", "name": "Dash"}, "unit_price": 1000}]})
        api.api_upsert_invoice({"invoice_number": "TEST-DSH-INV-1", "order_number": "TEST-DSH-SO-1",
                                "invoice_date": "2026-12-01", "due_date": "2026-12-02", "amount_untaxed": 1000})
        api.api_register_payment({"invoice_number": "TEST-DSH-INV-1", "reference": "P1", "amount": 400,
                                  "payment_date": "2026-12-03"})
        Dash = self.env["einv.v2.dashboard"]
        for period in ("month", "last_month", "30d", "quarter", "year", "last_year", "all"):
            for kind in (False, "onboarding", "renewal"):
                data = Dash.get_dashboard_data(period=period, kind=kind)
                self.assertEqual(len(data["kpis"]), 6)
                self.assertEqual(len(data["trend"]["labels"]), 12)
        data = Dash.get_dashboard_data(period="custom", date_from="2026-12-01", date_to="2026-12-31")
        kpi = {k["key"]: k for k in data["kpis"]}
        self.assertGreaterEqual(kpi["orders"]["value"], 1)
        self.assertGreaterEqual(kpi["collected"]["value"], 400)
        self.assertIn(("id", "in"), [tuple(d[:2]) for d in data["top_services"][0]["action"]["domain"]])
        # every domain the dashboard hands out must be searchable
        for k in data["kpis"]:
            self.env[k["action"]["model"]].search_count(k["action"]["domain"])
        for row in data["aging"] + data["by_kind"] + data["payment_split"]:
            self.env[row["action"]["model"]].search_count(row["action"]["domain"])
        for st in data["gap"]["stages"] + data["project"]["stages"] + data["project"]["erp"]:
            self.env[st["action"]["model"]].search_count(st["action"]["domain"])
        # API health is for V2 Administrators only; a User still gets the rest
        def user(login, group):
            return self.env["res.users"].create({"name": login, "login": login, "groups_id": [
                (6, 0, [self.env.ref("base.group_user").id, self.env.ref(group).id])]})
        admin = user("v2_dash_admin_test", "einvoicing_v2_order_rk.group_admin")
        reader = user("v2_dash_reader_test", "einvoicing_v2_order_rk.group_user")
        self.assertTrue(Dash.with_user(admin).get_dashboard_data(period="all")["api"])
        as_reader = Dash.with_user(reader).get_dashboard_data(period="all")
        self.assertFalse(as_reader["api"])
        self.assertEqual(len(as_reader["kpis"]), 6)

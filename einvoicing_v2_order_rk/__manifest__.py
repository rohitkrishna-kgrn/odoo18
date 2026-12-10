# -*- coding: utf-8 -*-
{
    "name": "Einvoicing V2 Order",
    "summary": "Read-only sale orders, products, invoices and payments received from the eInvoicing middleware by API",
    "description": """
Einvoicing V2 Order
===================

A standalone store for orders raised in the eInvoicing platform. It has its
own models and does not touch Sales, Products or Accounting.

* **Orders** keep the middleware's own order number. Sending the same number
  again updates the order (its lines are replaced).
* **Products** are matched by code (or name when there is no code), created
  once and reused after that.
* **Invoices** are linked to their order. They are plain records, not
  accounting entries.
* **Payments** mark an invoice paid or partly paid. The order shows its
  invoiced, paid and due amounts.
* **AML Requests**: every new order adds one. Accept opens a case in the AML
  module (New Request, like a submitted KYC form) and links the customer:
  an existing contact verified by email, or a new company contact. Bypass
  closes it with a reason.
* **Gap Assessments** and **Connector Projects** (Delivery menu): one per
  entity that bought the service. The platform owns the entity and commercial
  facts; the consultants own the delivery stage, consultant, dates, notes and
  ERP details, which a resync never changes. See doc/API_DELIVERY.md.
* **Dashboard**: period and kind filters; revenue, receivables, aging,
  renewals, AML, delivery pipelines, consultant workload, API health. Every
  figure opens the rows behind it.
* **Notifications** (Configuration): users told about new gap assessments /
  connector projects by email and Odoo inbox.
* Orders, invoices, payments and products are read-only in Odoo. Only the token-protected API writes. See
  doc/API.md.
""",
    "author": "KGRN Chartered Accountants",
    "website": "https://kgrnaudit.com",
    "category": "Sales",
    "version": "18.0.1.5.0",
    "license": "LGPL-3",
    # aml_automation_extended_rk: accepting an AML Request opens a case there.
    "depends": ["base", "mail", "web", "aml_automation_extended_rk"],
    "data": [
        "security/security.xml",
        "security/ir.model.access.csv",
        "data/ir_cron.xml",
        "data/ir_sequence.xml",
        "data/delivery_stage_data.xml",
        "data/notify_config_data.xml",
        "views/order_views.xml",
        "views/invoice_views.xml",
        "views/product_views.xml",
        "views/api_views.xml",
        "views/aml_review_views.xml",
        "views/delivery_views.xml",
        "views/notify_config_views.xml",
        "views/menus.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "einvoicing_v2_order_rk/static/src/dashboard/dashboard.scss",
            "einvoicing_v2_order_rk/static/src/dashboard/dashboard.js",
            "einvoicing_v2_order_rk/static/src/dashboard/dashboard.xml",
        ],
    },
    "post_init_hook": "post_init_hook",
    "installable": True,
    "application": True,
}

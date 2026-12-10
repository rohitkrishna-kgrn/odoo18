# Einvoicing V2 Order API: gap assessments and connector projects

Addendum to `API.md` (base URL, token, status codes, upsert rules) and
`API_ADDONS.md` (order kinds). Read those first; everything there still holds.

Base URL: `https://dev.dubaiaudit.com/api/einvoicing-v2`
Auth: `Authorization: Bearer <ODOO_V2_TOKEN>` (same token as every other call)

| Method | Path | What |
|---|---|---|
| `POST` | `/gap-assessments` | Upsert one gap assessment (one per entity that bought `gap-assessment`) |
| `GET` | `/gap-assessments?reference=GAP-2026-000123` | Read it back, including Odoo's delivery status |
| `POST` | `/projects` | Upsert one connector project (one per entity that bought any `connector-*` product) |
| `GET` | `/projects?reference=PRJ-2026-000456` | Read it back, including Odoo's delivery status |

Both are live on the Odoo side now.

---

## 1. Where they sit in the sync chain

They are steps 5 and 6 of the existing chain, sent only once the invoice that
carries the service line is paid:

1. products (optional)
2. order (`/orders`, `/renewals`, `/packs`, `/upgrades`, `/migrations`)
3. invoice (`/invoices`)
4. payment (`/payments`)
5. **`/gap-assessments`** for each entity that bought `gap-assessment`
6. **`/projects`** for each entity that bought a `connector-*` product

The ordering rule is unchanged: both answer **404** if the order or the
invoice they name has not reached Odoo yet. Retry after sending it. They also
answer **409** if the invoice belongs to a different order than the one named.

Odoo does not reject a record whose invoice is not yet marked paid in Odoo;
it shows the invoice's payment state on the record. Sending only after
payment is the middleware's rule to keep.

---

## 2. Who owns what (the important part)

Orders are the middleware's end to end and Odoo stores them read-only. These
two records are **shared**:

| Owner | Fields | On a repeat call |
|---|---|---|
| **Middleware** (commercial and customer facts) | `reference`, `status`, `order_number`, `invoice_number`, `application_reference`, `group_id`, `subscription_id`, the whole `entity` block, the whole `service` block, `erp.system` | **Refreshed** from the payload every time |
| **Odoo** (delivery, KGRN's consultants) | delivery status (stage), consultant, start / target / completed dates, delivery notes, and the ERP details `erp.version`, `erp.hosting`, `erp.technical_contact` | **Never touched** by a resync |

Consequences:

* Resend the whole record whenever anything upstream changes. It is safe:
  a resync can never move a live project back to "new" or unassign a
  consultant.
* **Do not send `delivery_status`.** It is Odoo's. If it is in the body it is
  ignored. Read it with `GET` if you need it.
* `status` is yours and takes only `sold` or `cancelled` (default `sold`).
  Cancelling keeps the record and its delivery history in Odoo, flagged
  Cancelled. Sending `sold` again reinstates it.
* `erp.version`, `erp.hosting` and `erp.technical_contact` are not asked
  during onboarding today, so send them empty or leave them out. If you do
  send a value later, Odoo uses it **only when its own field is still
  blank**. A value a consultant typed always wins.
* Odoo users cannot edit the middleware-owned fields; only this API can.

---

## 3. `POST /gap-assessments`

```json
{
  "reference": "GAP-2026-000123",
  "status": "sold",
  "order_number": "SO-2026-000123",
  "invoice_number": "KX-2026-000456",
  "application_reference": "APP-2026-000789",
  "group_id": "grp_8f2c",
  "subscription_id": "sub_19ab",
  "entity": {
    "legal_name": "Acme Trading LLC",
    "trn": "100000000000003",
    "peppol_id": "0235:1000000000",
    "trade_licence": "1234567",
    "nature_of_business": "General Trading",
    "address": {"line1": "Office 101, Example Tower", "city": "Dubai", "emirate": "Dubai", "country": "AE"},
    "contact": {"name": "Jane Doe", "designation": "CFO", "email": "jane@acme.example", "phone": "+971500000000"},
    "emaratax_email": "tax@acme.example",
    "plan": "growth"
  },
  "service": {
    "code": "gap-assessment",
    "name": "Gap Assessment",
    "quantity": 1,
    "unit_price": 2000.00,
    "tax_rate": 5,
    "subtotal": 2000.00,
    "tax_amount": 100.00,
    "total": 2100.00
  }
}
```

### Fields

| Field | Required | Notes |
|---|---|---|
| `reference` | yes | Upsert key. Must start with `GAP-` here (and `PRJ-` on `/projects`), otherwise 422. |
| `status` | no | `sold` (default) or `cancelled`. |
| `order_number` | yes | Must already exist in Odoo (404 otherwise). |
| `invoice_number` | yes | Must already exist and belong to that order (404 / 409). |
| `application_reference`, `group_id`, `subscription_id` | no | Stored as given. |
| `entity` | yes | Object. |
| `entity.legal_name` | yes | 422 if missing. |
| `entity.trn`, `peppol_id`, `trade_licence`, `nature_of_business`, `emaratax_email`, `plan` | no | Strings. |
| `entity.address` | no | A string, a list of lines, or an object. Objects are flattened to lines in this order: `line1, line2, street, building, area, city, emirate, state, po_box, postal_code, zip, country`, then any other keys. |
| `entity.contact` | no | `{name, designation, email, phone}`. |
| `service` | yes | **The service line as invoiced: its own price and VAT, not the invoice total.** |
| `service.code` | yes (or `name`) | Matched to the V2 product catalogue like order lines; never duplicated. |
| `service.quantity` | no | Default 1. |
| `service.unit_price`, `service.tax_rate` | no | Numbers. `tax_rate` is a percentage (5 = 5%). |
| `service.subtotal`, `service.tax_amount`, `service.total` | no | Send them to keep your rounding. Missing ones are worked out as `quantity x unit_price`, `subtotal x rate`, `subtotal + tax`. |

Currency is taken from the invoice.

---

## 4. `POST /projects`

Same body as `/gap-assessments`, with a `PRJ-` reference, the connector as
`service`, plus a mandatory `erp` block:

```json
{
  "reference": "PRJ-2026-000456",
  "status": "sold",
  "order_number": "SO-2026-000123",
  "invoice_number": "KX-2026-000456",
  "application_reference": "APP-2026-000789",
  "group_id": "grp_8f2c",
  "subscription_id": "sub_19ab",
  "entity": { "...": "exactly as for gap assessments" },
  "service": {
    "code": "connector-zoho", "name": "Zoho Books Connector",
    "quantity": 1, "unit_price": 5000.00, "tax_rate": 5,
    "subtotal": 5000.00, "tax_amount": 250.00, "total": 5250.00
  },
  "erp": {
    "system": "zoho",
    "version": null,
    "hosting": null,
    "technical_contact": {"name": null, "email": null, "phone": null}
  }
}
```

| Field | Required | Notes |
|---|---|---|
| `erp` | yes | Object. 422 if missing. |
| `erp.system` | yes | One of `odoo`, `zoho`, `quickbooks`, `business_central`. Derive it from `product.code`, never from user input. Anything else is 422. |
| `erp.version`, `erp.hosting` | no | Odoo-owned. Filled only while blank in Odoo. |
| `erp.technical_contact` | no | `{name, email, phone}`. Odoo-owned, same rule. |

An ERP you sell no connector for produces no project at all: do not call
`/projects` for it.

---

## 5. Responses

`200` on both create and update. `created` tells you which.

```json
{
  "success": true,
  "created": false,
  "project": {
    "id": 7,
    "reference": "PRJ-2026-000456",
    "status": "sold",
    "delivery_status": "uat",
    "order_number": "SO-2026-000123",
    "invoice_number": "KX-2026-000456",
    "application_reference": "APP-2026-000789",
    "group_id": "grp_8f2c",
    "subscription_id": "sub_19ab",
    "entity": { "legal_name": "Acme Trading LLC", "...": "..." },
    "service": { "code": "connector-zoho", "subtotal": 5000.0, "tax_amount": 250.0, "total": 5250.0, "currency": "AED", "...": "..." },
    "delivery": {
      "status": "uat", "status_label": "UAT", "delivered": false,
      "consultant": "A Consultant", "start_date": "2027-01-04",
      "target_date": "2027-02-15", "completed_date": null
    },
    "erp": { "system": "zoho", "version": "Zoho Books", "hosting": "Cloud", "technical_contact": { "...": "..." } }
  }
}
```

The gap assessment response is the same under the key `gap_assessment`,
without `erp`. `GET` returns the same object.

`delivery_status` is a stable code. The defaults are below; KGRN can rename,
add or archive stages in Odoo, so treat it as an open string, never an enum:

* gap assessments: `new`, `scheduled`, `in_progress`, `report_shared`, `completed`, `on_hold`
* projects: `new`, `requirements`, `setup`, `uat`, `live`, `on_hold`

`delivery.delivered` is `true` once the record reaches a finished stage
(`completed` / `live` by default).

### Errors

| Status | When |
|---|---|
| 400 | Body not JSON, or a block that must be an object is not |
| 401 | Missing or wrong token |
| 404 | `order_number` or `invoice_number` not in Odoo yet (retry after sending it); unknown reference on `GET` |
| 409 | The invoice belongs to another order |
| 422 | Missing `reference` / `order_number` / `invoice_number` / `entity` / `entity.legal_name` / `service` / `erp` / `erp.system`; wrong reference prefix; `status` not `sold`/`cancelled`; `erp.system` not one of the four; a non-numeric amount |

Every call, success or not, is in Odoo's API log.

---

## 6. Build checklist

- [ ] Send `/gap-assessments` and `/projects` as steps 5 and 6, only after the invoice carrying the service line is paid.
- [ ] One call per entity per service. `reference` is the key: `GAP-<year>-<6>` and `PRJ-<year>-<6>`, issued once and stored on your side.
- [ ] Treat 404 as "not yet": send the order / invoice first, then retry.
- [ ] Resend the whole record whenever anything upstream changes (entity details, plan, price, cancellation).
- [ ] **Never send `delivery_status`, and never expect a resync to change it.** Delivery belongs to Odoo; read it with `GET`.
- [ ] `status` is only `sold` or `cancelled`.
- [ ] `service` is the service line as invoiced (its own price and VAT), not the invoice total.
- [ ] `erp.system` is mandatory on projects and derived from `product.code`.
- [ ] Send `erp.version`, `erp.hosting`, `erp.technical_contact` empty for now; Odoo's consultants fill them in.
- [ ] No project call for an ERP without a connector.
- [ ] Do not put the Odoo token in a file, a log or a commit.

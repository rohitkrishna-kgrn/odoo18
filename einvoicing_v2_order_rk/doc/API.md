# Einvoicing V2 Order API: integration guide

This guide is for whoever builds the eInvoicing middleware connector. It
explains how to push **orders (with line items), products, invoices and
payments** into Odoo's *Einvoicing V2 Order* module.

Odoo stores everything **read-only**. Its users can see the records but never
edit them, so the middleware is the only writer and the source of truth. The
module is standalone: it does not create Odoo sales orders, Odoo products or
accounting entries.

> **Renewals, add-on packs, upgrades, migrations and payment reversals** have
> their own endpoints (`/renewals`, `/packs`, `/upgrades`, `/migrations`,
> `/payments/reverse`). They are described in **API_ADDONS.md**, which extends
> this guide. Every order now also has a `kind`; plain `/orders` calls are
> unchanged and default to `onboarding`.
>
> **Gap assessments and connector projects** (`/gap-assessments`, `/projects`)
> are described in **API_DELIVERY.md**. Unlike orders they are shared records:
> the middleware owns the commercial facts, Odoo owns the delivery.

---

## 1. Connection

| Setting | Value |
|---|---|
| Base URL | `https://dev.dubaiaudit.com/api/einvoicing-v2` |
| Auth | Static token. Send it as `Authorization: Bearer <token>` (or `X-Api-Key: <token>`) on **every** call |
| Content type | `application/json` (UTF-8) for every POST body |
| Response | Always JSON, always with `"success": true` or `false` |

Put two values in the middleware's environment:

```env
ODOO_V2_BASE_URL=https://dev.dubaiaudit.com/api/einvoicing-v2
ODOO_V2_TOKEN=<copy from Odoo: Einvoicing V2 Order > Configuration > API Access>
```

The token is shown to Odoo administrators under **Einvoicing V2 Order ›
Configuration › API Access**, with a copy button. An administrator can
**regenerate** it there; the old token stops working at once, so update the
env when that happens. A missing or wrong token answers `401`.

Check the connection first:

```bash
curl -H "Authorization: Bearer $ODOO_V2_TOKEN" "$ODOO_V2_BASE_URL/ping"
# {"message": "Token accepted", "database": "live", "success": true}
```

---

## 2. Rules every endpoint follows

1. **Upsert by your own number.** An order is identified by `order_number`, an
   invoice by `invoice_number` and a product by `code`. Sending the same number
   again **updates** the record and never creates a duplicate. Retrying any
   call is therefore safe.
2. **Order of calls:** create the order **before** its invoice, and the
   invoice **before** its payments. An invoice for an unknown order answers
   `404`.
3. **Products are automatic.** You never have to create products first.
   Every order line carries its product, and Odoo creates it the first time it
   sees it and reuses it after that (see §3). `POST /products` exists only if
   you want to load the catalogue up front.
4. **Very little is mandatory.** The only required fields are the identifying
   numbers (`order_number`, `invoice_number`, plus `order_number` on an
   invoice). Everything else is optional.
5. **Atomic.** A call either applies completely or not at all. A failed call
   leaves nothing half-written.
6. **Dates** are `YYYY-MM-DD`. A full ISO date-time is also accepted, and only
   its date is kept. **Amounts** are JSON numbers. **Currency** is an ISO code
   such as `"AED"`, and the default is the Odoo company currency (AED).
7. Every call, successful or not, is logged in Odoo (Configuration › API Log)
   with the request and the response, and kept for 90 days.

### Status codes

| Code | Meaning | What the middleware should do |
|---|---|---|
| 200 | Applied (created or updated) | Store nothing extra. The response echoes the record |
| 400 | Body is not valid JSON, or has the wrong shape | Fix the payload. Do not retry as-is |
| 401 | Missing or invalid token | Check `ODOO_V2_TOKEN`. Alert, do not retry in a loop |
| 404 | The record you referred to does not exist (e.g. the invoice's order) | Send the parent first, then retry |
| 409 | Conflict (invoice already on another order, cancelled invoice, two identical writes at the same moment) | Read `error`. Retry once for a concurrent write |
| 413 | Body over 5 MB, or more than 2,000 lines on one order | Split it |
| 422 | A field has a bad value (unknown currency, bad date, non-numeric amount, unknown status) | Fix the field named in `details.field` |
| 500 | Unexpected error in Odoo | Retry with backoff (e.g. 1 min, 5 min, 30 min), then alert |

Error body:

```json
{ "success": false, "error": "'order_date' must be a date like 2026-12-08",
  "details": { "field": "order_date", "value": "08/12/2026" } }
```

---

## 3. Products: how matching works

A product is matched **by `code`**, ignoring case and extra spaces:
`"SUB-01"`, `"sub-01 "` and `" Sub-01"` are the same product. A product with
no code is matched by its **name**, in the same way.

* **First time seen:** it is created with the name, description, unit,
  unit price and tax rate you send.
* **Seen again:** the existing product is **reused**. A repeat never
  overwrites what Odoo already holds; it only fills fields that were empty.
  The price on each **order line** is what counts for that order, so a price
  change shows on the line, not on the product.
* If a product was first sent without a code and later arrives with a code and
  the same name, it takes that code.

**Always send a stable `code`** (your product id or SKU). Matching by name is
a fallback only.

---

## 4. Endpoints

### 4.1 `GET /ping`
Checks the token. Returns `200` with `{"message": "Token accepted"}`.

---

### 4.2 `POST /orders`: create or update an order and its lines

```json
{
  "order_number": "SO-2026-000123",
  "external_id": "8f2c1e9a",
  "order_date": "2026-12-08",
  "status": "confirmed",
  "currency": "AED",
  "reference": "PO-7781",
  "notes": "Annual plan",
  "customer": {
    "id": "CUST-0042",
    "name": "Acme Trading LLC",
    "trn": "100000000000003",
    "peppol_id": "0235:100000000000003",
    "email": "ap@acme.example",
    "phone": "+971500000000",
    "address": "Office 12, Business Bay, Dubai"
  },
  "lines": [
    {
      "product": { "code": "SUB-ANNUAL", "name": "Annual Subscription", "uom": "Year",
                   "unit_price": 3000, "tax_rate": 5, "description": "12 months" },
      "description": "Annual Subscription 2026-27",
      "quantity": 1,
      "unit_price": 3000,
      "discount": 0,
      "tax_rate": 5
    },
    {
      "product": { "code": "ONBOARD", "name": "Onboarding" },
      "quantity": 2, "unit_price": 500, "tax_rate": 5, "discount": 10
    }
  ]
}
```

| Field | Required | Notes |
|---|---|---|
| `order_number` | **yes** | Your order number. It is the order's number in Odoo, and also the upsert key |
| `external_id` | no | Your internal id, for reference |
| `order_date` | no | `YYYY-MM-DD` |
| `status` | no | `draft`, `confirmed` (default), `completed` or `cancelled` |
| `currency` | no | ISO code, default `AED` |
| `reference`, `notes` | no | Free text |
| `customer.*` | no | Stored on the order as plain fields (`id`, `name`, `trn`, `peppol_id`, `email`, `phone`, `address`) |
| `lines` | no | See below. **When `lines` is present it replaces all lines of the order. When it is absent, the existing lines are kept** (useful for a header-only update such as a status change) |

**Line fields:**

| Field | Notes |
|---|---|
| `product` | Object with `code` and/or `name` (one of them is required), plus optional `description`, `uom`, `unit_price`, `tax_rate`. Instead of nesting, you may put `code`/`name` directly on the line |
| `quantity` | Default 1 |
| `unit_price` | Default: the product's stored price |
| `discount` | Percent, default 0 |
| `tax_rate` | Percent, default: the product's stored rate |
| `description` | Default: the product name |
| `uom` | Unit label, default: the product's |
| `subtotal`, `tax_amount`, `total` | Optional. Send them to keep your own rounding. When missing they are worked out as `qty × price × (1 − discount%)`, then `× tax%`, rounded to 2 decimals |

The order totals are the sum of its lines.

**Response (200):**

```json
{
  "success": true,
  "created": true,
  "products_created": ["SUB-ANNUAL", "ONBOARD"],
  "products_reused": [],
  "order": {
    "id": 12, "order_number": "SO-2026-000123", "status": "confirmed", "currency": "AED",
    "amount_untaxed": 3900.0, "amount_tax": 195.0, "amount_total": 4095.0,
    "amount_invoiced": 0.0, "amount_paid": 0.0, "amount_due": 0.0,
    "invoice_status": "not_invoiced", "payment_status": "not_paid",
    "customer": { "name": "Acme Trading LLC", "trn": "100000000000003", "...": "..." },
    "lines": [ { "product_code": "SUB-ANNUAL", "quantity": 1.0, "unit_price": 3000.0,
                 "subtotal": 3000.0, "tax_amount": 150.0, "total": 3150.0, "...": "..." } ],
    "invoices": []
  }
}
```

`created` is `false` when the order already existed and was updated.

---

### 4.3 `GET /orders?order_number=SO-2026-000123`
Returns the order exactly as stored, with its lines, invoices, payments and
statuses (same shape as above). Unknown number: `404`.

Every new order also gets an **AML review** in Odoo, which the KGRN AML team
accepts or bypasses. The middleware does nothing for it, but the order
response shows where it stands:

```json
"aml_review": { "reference": "V2AML00001", "state": "pending",
                "aml_reference": null, "aml_status": null }
```

`state` is `pending`, `accepted` or `bypassed`. Once the order is accepted,
`aml_reference` / `aml_status` show the AML case (e.g. `"AML000031"`, `"new"`).

---

### 4.4 `POST /invoices`: create or update an invoice on an order

```json
{
  "invoice_number": "INV-2026-000456",
  "order_number": "SO-2026-000123",
  "external_id": "c41d",
  "invoice_date": "2026-12-08",
  "due_date": "2027-01-07",
  "status": "issued",
  "currency": "AED",
  "amount_untaxed": 3900,
  "amount_tax": 195,
  "amount_total": 4095,
  "notes": "",
  "payments": [
    { "reference": "TXN-998877", "amount": 4095, "payment_date": "2026-12-08", "method": "bank_transfer" }
  ]
}
```

| Field | Required | Notes |
|---|---|---|
| `invoice_number` | **yes** | Upsert key |
| `order_number` | **yes** | The order must already exist (`404` otherwise). An invoice cannot move to a different order (`409`) |
| `invoice_date`, `due_date` | no | `YYYY-MM-DD` |
| `status` | no | `draft`, `issued` (default) or `cancelled`. A **cancelled** invoice no longer counts towards the order's invoiced or paid totals, and cannot take payments |
| `currency` | no | Default: the order's currency |
| `amount_untaxed`, `amount_tax` | no | Default 0 |
| `amount_total` | no | Default `amount_untaxed + amount_tax` |
| `payments` | no | Optional shortcut: the same objects as `POST /payments` (without `invoice_number`), applied after the invoice is saved |

An order can have several invoices (e.g. instalments). The order's
`amount_invoiced` is the total of its non-cancelled invoices.

**Response (200):** `{"success": true, "created": true, "invoice": {...}, "payments": [...], "order": {summary}}`.
The `invoice` object carries `amount_total`, `amount_paid`, `amount_due`,
`payment_state`, `paid_date` and its `payments`.

### 4.5 `GET /invoices?invoice_number=INV-2026-000456`
Returns the invoice with its payments, plus the order summary. Unknown number: `404`.

---

### 4.6 `POST /payments`: record a payment / mark an invoice paid

```json
{
  "invoice_number": "INV-2026-000456",
  "reference": "TXN-998877",
  "amount": 4095,
  "payment_date": "2026-12-08",
  "method": "bank_transfer",
  "notes": ""
}
```

| Field | Required | Notes |
|---|---|---|
| `invoice_number` | **yes** | The invoice must exist |
| `reference` | strongly recommended | Your payment/transaction id. **The same reference on the same invoice is recorded only once.** A repeat answers `200` with `"duplicate": true`, so retries are safe. Without a reference, every call adds a payment |
| `amount` | no | **Leave it out to mark the invoice fully paid**: the remaining due amount is recorded. If the invoice is already fully paid, the answer is `200` with `"already_paid": true` and nothing is added |
| `payment_date` | no | Default today |
| `method`, `notes` | no | Free text |

Partial payments are fine. Send one call per payment.

**Response (200):**

```json
{
  "success": true,
  "payment": { "id": 7, "invoice_number": "INV-2026-000456", "reference": "TXN-998877",
               "amount": 4095.0, "payment_date": "2026-12-08", "created": true, "duplicate": false },
  "invoice": { "payment_state": "paid", "amount_paid": 4095.0, "amount_due": 0.0, "paid_date": "2026-12-08", "...": "..." },
  "order":   { "order_number": "SO-2026-000123", "invoice_status": "invoiced", "payment_status": "paid",
               "amount_invoiced": 4095.0, "amount_paid": 4095.0, "amount_due": 0.0, "...": "..." }
}
```

---

### 4.7 `POST /products`: optional catalogue load

Accepts one product object, a list of them, or `{"products": [...]}`:

```json
{ "products": [
  { "code": "SUB-ANNUAL", "name": "Annual Subscription", "uom": "Year", "unit_price": 3000, "tax_rate": 5 },
  { "code": "ONBOARD", "name": "Onboarding", "unit_price": 500, "tax_rate": 5 }
] }
```

Response: `{"success": true, "products": [{... "created": true}], "created": 2, "reused": 0}`.

### 4.8 `GET /products?code=SUB-ANNUAL`
Returns one product. Unknown code: `404`.

---

## 5. Statuses Odoo works out

| Record | Field | Values |
|---|---|---|
| Invoice | `payment_state` | `not_paid` → `partial` → `paid` (paid = payments ≥ total) |
| Order | `invoice_status` | `not_invoiced`, `partial` (invoiced < order total), `invoiced` |
| Order | `payment_status` | `not_paid`, `partial`, `paid` (all invoiced amount is paid) |
| Order | `amount_due` | invoiced − paid |

You never send these. They follow from the invoices and payments.

### 5.1 Accounting (since 1.6.0)

Odoo posts every invoice to its Accounting as a customer invoice **under your
invoice number** (`KX-2026-000016` stays `KX-2026-000016`), with the order's
lines and VAT, and every payment as a customer payment matched with it. A
reversal is posted as a customer refund; a `cancelled` invoice gets a credit
note. Odoo never sends these invoices back to the eInvoicing platform.

Invoice and payment objects in every response carry:

```json
"accounting": {"state": "synced", "document": "KX-2026-000016", "note": null}
```

| `state` | Meaning |
|---|---|
| `synced` | Posted in Accounting (`document` = the Odoo number) |
| `pending` | Waiting, e.g. no bank journal is set yet for that payment `method`; `note` says why |
| `error` | Accounting refused it (e.g. a VAT rate nobody mapped); `note` says why |
| `skipped` | Not posted: a `draft` invoice, or one cancelled before it was posted |

This never changes the HTTP status: the call succeeds as soon as Odoo has
stored your data, and Odoo retries anything pending or in error every
10 minutes. Keep sending `method` on payments (`stripe`, `bank_transfer`, …);
each method is mapped to a bank journal in Odoo. If you resend an invoice
with different amounts or lines, Odoo re-posts it under the same number.

---

## 6. Recommended connector flow

1. When an order is created or changed in the platform: `POST /orders` with the
   full order **including all lines**.
2. When an invoice is issued: `POST /invoices` (the order must have been sent).
   If it is cancelled later, re-send it with `"status": "cancelled"`.
3. When money is received: `POST /payments` with the transaction id as
   `reference`. To simply mark it paid, leave `amount` out.
4. Treat `200` as done. On `500` or a network error, retry with backoff. Every
   call is idempotent, so a retry never duplicates anything.
5. To check what Odoo holds, `GET /orders?order_number=...`.

### Minimal client (Node.js 18+)

```js
const BASE = process.env.ODOO_V2_BASE_URL;
const TOKEN = process.env.ODOO_V2_TOKEN;

async function odooV2(method, path, body, attempt = 1) {
  let res;
  try {
    res = await fetch(BASE + path, {
      method,
      headers: { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/json" },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch (networkError) {
    if (attempt < 4) { await new Promise(r => setTimeout(r, 2 ** attempt * 15000)); return odooV2(method, path, body, attempt + 1); }
    throw networkError;
  }
  const data = await res.json();
  if (res.status >= 500 && attempt < 4) {
    await new Promise(r => setTimeout(r, 2 ** attempt * 15000));
    return odooV2(method, path, body, attempt + 1);
  }
  if (!data.success) {
    const err = new Error(`Odoo V2 ${res.status}: ${data.error}`);
    err.status = res.status; err.details = data.details;
    throw err;
  }
  return data;
}

// usage
await odooV2("POST", "/orders", order);
await odooV2("POST", "/invoices", invoice);
await odooV2("POST", "/payments", { invoice_number: invoice.invoice_number, reference: txnId });
```

### Integration checklist
- [ ] `GET /ping` answers 200 with the env token
- [ ] Every product line has a stable `code`
- [ ] Orders are always sent with their complete `lines` list (it replaces the old one)
- [ ] Invoices are sent only after their order
- [ ] Every payment carries the transaction id as `reference`
- [ ] Non-2xx responses are logged with `error` and `details`. Only 5xx and network errors are retried

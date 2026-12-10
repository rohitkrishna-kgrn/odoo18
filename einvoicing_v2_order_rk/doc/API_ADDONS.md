# Einvoicing V2 Order API: renewals, packs, upgrades, migrations, reversals

This is an addendum to `API.md`, which still holds for everything not
mentioned here (base URL, token, upsert rules, status codes, products,
invoices, payments). Read `API.md` first.

It covers what the Odoo side now supports so the middleware can mirror
**every** billing invoice kind, not just onboarding:

| Billing invoice kind | Odoo endpoint for its order | AML review in Odoo |
|---|---|---|
| `onboarding` | `POST /orders` (unchanged) | yes |
| `renewal` | `POST /renewals` | no |
| `pack` | `POST /packs` | no |
| `upgrade` | `POST /upgrades` | no |
| `migration` | `POST /migrations` | yes |

It also adds **`POST /payments/reverse`**, which closes the "a reversed
payment leaves Odoo overstating what was received" gap.

Base URL and auth are unchanged: `https://dev.dubaiaudit.com/api/einvoicing-v2`,
`Authorization: Bearer <ODOO_V2_TOKEN>`.

---

## 1. The keying decision (confirmed on the Odoo side)

**One Odoo order per billing invoice.** Re-key the sync from Application to
BillingInvoice:

* `order_number` comes from the same `SO-<year>-<6 digits>` sequence as
  onboarding, issued once per billing invoice and stored on that invoice
  (move the `odoo` sub-document onto BillingInvoice).
* `invoice_number` is the billing invoice's own number, as today.
* The Application only supplies the richer customer block when one exists.
  For renewal, pack, upgrade and migration, build the customer from the
  group, its first entity and the invoice's `billTo`.

Why the Odoo API forces this rather than appending to the onboarding order:

1. **Order upsert replaces all lines.** Appending a renewal to the onboarding
   order would mean re-sending every past line on every sync, so the order
   would grow without end.
2. **An invoice can never move to another order** (`409`).
3. **Order totals and statuses are per order.** One order per billing invoice
   keeps "paid / due / invoiced" meaningful for that purchase, instead of
   blurring years of renewals together.

To keep the history connected, every follow-on order may name the order it
follows (`related_order_number`, see §2). Odoo links them and shows the
follow-on orders on the original order's form.

---

## 2. The four kind endpoints

`POST /renewals`, `POST /packs`, `POST /upgrades` and `POST /migrations` each
take **exactly the body of `POST /orders`** (`order_number`, dates, currency,
customer, lines, ...), plus the fields below. Each is an upsert keyed by
`order_number`, exactly like `/orders`. Retries are safe, and sending `lines`
replaces the lines.

The endpoint fixes the kind, so a renewal can never land as a first purchase
because a field was missing.

### Extra fields (all optional except `upgrade` on `/upgrades`)

| Field | Type | Meaning in Odoo |
|---|---|---|
| `group_id` | string | Your group id. Shown on the order, filterable and groupable |
| `subscription_id` | string | Your subscription id |
| `related_order_number` | string | The Odoo order this one follows on from, normally the group's **onboarding** order number (the one on its Application). If Odoo has it, the orders are linked. If not yet, the number is kept and linked automatically when that order arrives. It cannot be the order itself (`422`) |
| `period_start`, `period_end` | `YYYY-MM-DD` | The billing period this order covers, e.g. the renewal year. `period_end` before `period_start` is `422` |
| `upgrade` | object | **Required on `/upgrades`** (`422` without it): `{"entity": "<entity id>", "from_plan": "<fromPlanKey>", "to_plan": "<toPlanKey>"}` from `invoice.upgrade`. Accepted (optional) on other kinds |
| `kind` | string | Optional. If you send it, it must match the endpoint, otherwise `422` |

These extra fields are also accepted on `POST /orders`. There, `kind` may be
`onboarding` (default), `renewal`, `pack`, `upgrade` or `migration`. The
dedicated endpoints are preferred, because the kind cannot be forgotten.

### Rules

* **A kind never changes.** Re-sending an existing `order_number` to a
  different kind's endpoint answers `409` with `details.kind` = the stored
  kind. This catches a number issued twice.
* Status and notes stay yours (`status`: `draft` / `confirmed` / `completed`
  / `cancelled`). The kind is shown as its own coloured column in Odoo, so you
  do not need to encode it in `notes`. Notes are still free text if you want
  to add, e.g., "Renewal 2027 for SUB-123".

### Examples

**Renewal** (raised by the renewal sweep):

```json
POST /renewals
{
  "order_number": "SO-2026-000187",
  "order_date": "2026-12-31",
  "status": "confirmed",
  "currency": "AED",
  "group_id": "GRP-0042",
  "subscription_id": "SUB-0042-01",
  "related_order_number": "SO-2025-000031",
  "period_start": "2027-01-01",
  "period_end": "2027-12-31",
  "reference": "KX-REN-2026-0187",
  "notes": "Annual renewal 2027",
  "customer": { "id": "GRP-0042", "name": "Acme Trading LLC", "trn": "100000000000003",
                "email": "ap@acme.example", "address": "Business Bay, Dubai" },
  "lines": [
    { "product": { "code": "PLAN-GROWTH", "name": "Growth plan (annual)" },
      "quantity": 1, "unit_price": 6000, "tax_rate": 5,
      "subtotal": 6000, "tax_amount": 300, "total": 6300 }
  ]
}
```

**Pack** (extra eDocuments bought mid-term):

```json
POST /packs
{
  "order_number": "SO-2026-000188",
  "order_date": "2026-12-09",
  "group_id": "GRP-0042",
  "subscription_id": "SUB-0042-01",
  "related_order_number": "SO-2025-000031",
  "notes": "Add-on: 1,000 eDocuments",
  "customer": { "id": "GRP-0042", "name": "Acme Trading LLC" },
  "lines": [
    { "product": { "code": "PACK-1000", "name": "eDocument pack 1,000" },
      "quantity": 1, "unit_price": 500, "tax_rate": 5,
      "subtotal": 500, "tax_amount": 25, "total": 525 }
  ]
}
```

**Upgrade** (entity moves to a bigger plan):

```json
POST /upgrades
{
  "order_number": "SO-2026-000189",
  "group_id": "GRP-0042",
  "subscription_id": "SUB-0042-01",
  "related_order_number": "SO-2025-000031",
  "upgrade": { "entity": "ENT-0042-2", "from_plan": "starter", "to_plan": "growth" },
  "period_start": "2026-12-09",
  "period_end": "2026-12-31",
  "customer": { "id": "GRP-0042", "name": "Acme Trading LLC" },
  "lines": [
    { "product": { "code": "UPG-STARTER-GROWTH", "name": "Upgrade starter to growth (pro rata)" },
      "quantity": 1, "unit_price": 210, "tax_rate": 5,
      "subtotal": 210, "tax_amount": 10.5, "total": 220.5 }
  ]
}
```

**Migration** (a v1 group moving to v2): same shape with `POST /migrations`.
`related_order_number` is usually absent, because the group has no earlier V2
order.

**Response** (all four): exactly as `POST /orders` (`created`,
`products_created`, `products_reused`, `order`). The `order` object now also
carries:

```json
"kind": "renewal",
"group_id": "GRP-0042",
"subscription_id": "SUB-0042-01",
"related_order_number": "SO-2025-000031",
"period_start": "2027-01-01",
"period_end": "2027-12-31",
"upgrade": null,
"aml_review": { "required": false, "reference": null, "state": null,
                "aml_reference": null, "aml_status": null }
```

`aml_review.required` is `true` only for onboarding and migration. Those are
a group's first V2 purchase, so KGRN's AML team reviews them. Renewals, packs
and upgrades sell more to a client already reviewed. The middleware does
nothing about AML; this is information only.

---

## 3. Invoices and payments for these kinds

No change. Use `POST /invoices` and `POST /payments` from `API.md`:

* `POST /invoices` with `invoice_number` = the billing invoice number and
  `order_number` = the order created above. The order must exist (`404`
  otherwise), so always send the order first.
* **Void** a billing invoice of any kind by re-sending it with
  `"status": "cancelled"`. It then stops counting towards the order's
  invoiced / paid totals and refuses new payments (`409`).
* `POST /payments` with `reference` = **`KXP-<payment id>`** (never the bank
  reference, which can be blank or repeated). Put the human / bank reference
  in `notes`. A partial payment is just a payment with `amount`. Leave
  `amount` out to settle the rest.
* Do **not** nest payments in the invoice payload, so a resync never
  re-applies them. Send them with `POST /payments`, which dedupes on
  `reference`.

---

## 4. `POST /payments/reverse`: undo a payment

Use it when a payment is refunded, charged back or bounces. Nothing is
deleted: Odoo adds a **reversal row with a negative amount** that points at
the original payment, so the invoice's `amount_paid` / `amount_due` /
`payment_state` and the order's totals correct themselves, and the money
trail stays complete.

```json
POST /payments/reverse
{
  "invoice_number": "KX-2026-000412",
  "reference": "KXP-66f1c0e2a9b3",
  "reason": "Card chargeback, bank ref CB-77812",
  "reversal_date": "2026-12-10",
  "amount": 6300
}
```

| Field | Required | Notes |
|---|---|---|
| `invoice_number` | **yes** | The invoice the payment was recorded on |
| `reference` | **yes** | The **original** payment's reference (`KXP-<payment id>`) |
| `amount` | no | Default: the whole original amount. A partial reversal can be at most the original amount (`422` above it, or at zero or below) |
| `reason` | no | Free text, shown on the reversal. Put the bank / processor reference here |
| `reversal_date` | no | Default today |
| `reversal_reference` | no | Default `<reference>-REV` (e.g. `KXP-66f1c0e2a9b3-REV`) |

* **One reversal per payment, so retries are safe.** Reversing the same
  payment again answers `200` with `"duplicate": true` and the reversal
  already recorded. Nothing changes.
* Unknown invoice, or no payment with that reference on it: `404`.
* It works on a cancelled invoice too, because money can still go back.

**Response (200):**

```json
{
  "success": true,
  "reversal": { "id": 91, "invoice_number": "KX-2026-000412", "reference": "KXP-66f1c0e2a9b3-REV",
                "amount": -6300.0, "payment_date": "2026-12-10", "is_reversal": true,
                "reverses": "KXP-66f1c0e2a9b3", "reversed": false, "created": true, "duplicate": false },
  "invoice":  { "payment_state": "not_paid", "amount_paid": 0.0, "amount_due": 6300.0, "...": "..." },
  "order":    { "order_number": "SO-2026-000187", "kind": "renewal", "payment_status": "not_paid", "...": "..." }
}
```

Every payment object (in `/payments`, `/invoices` and `GET` responses) now
also carries `is_reversal`, `reverses` (the original's reference on a
reversal row) and `reversed` (true on an original that has been reversed).

**For the middleware:** where the "payment reversed" hook (routes/accounts.js)
currently only logs at error for a human to fix Odoo, call
`POST /payments/reverse` with the payment's `KXP-<id>` instead, as part of the
same self-healing chain (order, then invoices, then payments, then reversals).
Keep a warning log if the call fails, and leave the record pending for the
sweeper like any other push.

---

## 5. Sync chain per billing invoice

For **any** kind, one sync sends the whole chain, every call an upsert:

1. `POST /orders` | `/renewals` | `/packs` | `/upgrades` | `/migrations` with
   the full order and **all** its lines.
2. `POST /invoices` for the billing invoice (re-sent with
   `"status": "cancelled"` if voided).
3. `POST /payments` for each payment on it (`KXP-<payment id>`).
4. `POST /payments/reverse` for each reversed payment.

A second identical sync changes nothing in Odoo: the same order number
updates, the same invoice number updates, and a payment or reversal with the
same reference is reported as `duplicate`. Any failure can simply be retried
by the sweeper.

### New status codes on these endpoints

| Code | When |
|---|---|
| `409` | `order_number` already exists with a different kind |
| `422` | `/upgrades` without an `upgrade` block. `kind` in the body differs from the endpoint. Unknown `kind` on `/orders`. `period_end` before `period_start`. `related_order_number` equal to `order_number`. A reversal `amount` at zero or below, or above the original |
| `404` | `/payments/reverse` for an unknown invoice or payment reference |

---

## 6. What a stub Odoo must enforce (for the middleware's tests)

So the middleware's stub matches the real contract:

* Token check on every route (`401`).
* `/renewals`, `/packs`, `/upgrades`, `/migrations`: an upsert by
  `order_number` with the kind fixed. `409` when the number already exists
  with another kind. `422` for `/upgrades` without `upgrade`. `422` when the
  body `kind` differs.
* `/invoices`: `404` when the order is unknown. `409` when the invoice
  already belongs to another order.
* `/payments`: dedupe on (invoice, `reference`) → `200`, `duplicate: true`.
  No `amount` = settle the remaining due.
* `/payments/reverse`: `404` unknown invoice or reference. One reversal per
  payment (repeat → `200`, `duplicate: true`). A negative amount reduces
  `amount_paid`.
* Order `invoice_status` / `payment_status` follow from its non-cancelled
  invoices and the sum of their payments (reversals included).

---

## 7. Checklist

- [ ] `order_number` per billing invoice from `SO-<year>-<6>`, stored on the BillingInvoice
- [ ] renewal / pack / upgrade / migration sent to their own endpoint
- [ ] `group_id`, `subscription_id` on every kind, and `related_order_number` = the group's onboarding order when it has one
- [ ] `period_start` / `period_end` on renewals (and on upgrades when pro rata)
- [ ] `upgrade {entity, from_plan, to_plan}` on every upgrade
- [ ] invoices after their order. Voids re-sent as `cancelled`
- [ ] payments as `KXP-<payment id>`, never nested in the invoice
- [ ] reversed payments sent to `/payments/reverse` instead of only logged
- [ ] a second identical sync reports no changes (`created: false`, `duplicate: true`)

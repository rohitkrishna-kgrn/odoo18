# -*- coding: utf-8 -*-
"""Data for the Einvoicing V2 dashboard (client action einv_v2.dashboard).

One call returns every figure for the chosen period and order kind. Each
clickable figure carries the model and domain of the rows behind it, so the
dashboard can open exactly those rows. Amounts are converted to the company
currency. Reads run as the user: every V2 role reads every row.
"""
from collections import defaultdict
from datetime import date, datetime, time, timedelta

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models

from .order import ORDER_KIND, PAYMENT_STATUS

PERIODS = ("month", "last_month", "30d", "quarter", "year", "last_year", "all", "custom")
AGING = [("not_due", "Not due"), ("1_30", "1-30 days"), ("31_60", "31-60 days"),
         ("61_90", "61-90 days"), ("90p", "90+ days")]


class EinvV2Dashboard(models.AbstractModel):
    _name = "einv.v2.dashboard"
    _description = "Einvoicing V2 Dashboard"

    # ------------------------------------------------------------- helpers
    @api.model
    def _range(self, period, date_from, date_to):
        today = fields.Date.context_today(self)
        if period == "month":
            start = today.replace(day=1)
            end = start + relativedelta(months=1, days=-1)
        elif period == "last_month":
            end = today.replace(day=1) - timedelta(days=1)
            start = end.replace(day=1)
        elif period == "30d":
            start, end = today - timedelta(days=29), today
        elif period == "quarter":
            start = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
            end = start + relativedelta(months=3, days=-1)
        elif period == "year":
            start, end = date(today.year, 1, 1), date(today.year, 12, 31)
        elif period == "last_year":
            start, end = date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
        elif period == "custom" and (date_from or date_to):
            start = fields.Date.to_date(date_from) if date_from else date(2000, 1, 1)
            end = fields.Date.to_date(date_to) if date_to else today
            if end < start:
                start, end = end, start
        else:
            return None, None, None, None
        length = (end - start).days + 1
        prev_end = start - timedelta(days=1)
        if period in ("month", "last_month"):
            prev_start = (start - relativedelta(months=1))
            prev_end = start - timedelta(days=1)
        elif period == "quarter":
            prev_start = start - relativedelta(months=3)
        elif period in ("year", "last_year"):
            prev_start = start - relativedelta(years=1)
        else:
            prev_start = prev_end - timedelta(days=length - 1)
        return start, end, prev_start, prev_end

    @staticmethod
    def _date_dom(field, start, end):
        if not start:
            return []
        return [(field, ">=", fields.Date.to_string(start)), (field, "<=", fields.Date.to_string(end))]

    @staticmethod
    def _dt_dom(field, start, end):
        if not start:
            return []
        return [(field, ">=", fields.Datetime.to_string(datetime.combine(start, time.min))),
                (field, "<=", fields.Datetime.to_string(datetime.combine(end, time.max)))]

    def _order_date_dom(self, start, end):
        """Order date, or the day it reached Odoo when the platform sent none."""
        if not start:
            return []
        return ["|", "&", "&", ("order_date", "!=", False), *self._date_dom("order_date", start, end),
                "&", "&", ("order_date", "=", False), *self._dt_dom("received_at", start, end)]

    def _converter(self):
        company = self.env.company
        target = company.currency_id
        today = fields.Date.context_today(self)
        cache = {}

        def convert(amount, currency):
            if not amount or not currency or currency == target:
                return amount or 0.0
            if currency.id not in cache:
                cache[currency.id] = currency._convert(1.0, target, company, today, round=False)
            return amount * cache[currency.id]
        return convert

    @staticmethod
    def _delta(cur, prev):
        if prev is None:
            return None
        if not prev:
            return None if not cur else 100.0
        return round((cur - prev) / abs(prev) * 100.0, 1)

    @staticmethod
    def _act(model, domain, name, views=None):
        return {"model": model, "domain": domain, "name": name, "views": views or ["list", "form"]}

    # ---------------------------------------------------------------- main
    @api.model
    def get_dashboard_data(self, period="year", date_from=False, date_to=False, kind=False):
        period = period if period in PERIODS else "year"
        kind = kind if kind in dict(ORDER_KIND) else False
        start, end, prev_start, prev_end = self._range(period, date_from, date_to)
        convert = self._converter()
        today = fields.Date.context_today(self)
        Order = self.env["einv.v2.order"]
        Invoice = self.env["einv.v2.invoice"]
        Payment = self.env["einv.v2.payment"]

        kind_order = [("kind", "=", kind)] if kind else []
        kind_rel = [("order_id.kind", "=", kind)] if kind else []
        live_order = [("status", "!=", "cancelled")]
        live_inv = [("status", "!=", "cancelled")]

        def order_figs(s, e):
            dom = live_order + kind_order + self._order_date_dom(s, e)
            orders = Order.search(dom)
            return dom, orders, sum(convert(o.amount_total, o.currency_id) for o in orders)

        def inv_figs(s, e):
            dom = live_inv + kind_rel + self._date_dom("invoice_date", s, e)
            invs = Invoice.search(dom)
            return dom, invs, sum(convert(i.amount_total, i.currency_id) for i in invs)

        def pay_figs(s, e):
            dom = kind_rel + self._date_dom("payment_date", s, e)
            pays = Payment.search(dom)
            return dom, pays, sum(convert(p.amount, p.currency_id) for p in pays)

        o_dom, orders, o_val = order_figs(start, end)
        i_dom, invoices, i_val = inv_figs(start, end)
        p_dom, payments, p_val = pay_figs(start, end)
        prev = start is not None
        if prev:
            _d, prev_orders, prev_o_val = order_figs(prev_start, prev_end)
            _d, _i, prev_i_val = inv_figs(prev_start, prev_end)
            _d, _p, prev_p_val = pay_figs(prev_start, prev_end)

        # point-in-time receivables (not period-bound)
        open_dom = live_inv + kind_rel + [("amount_due", ">", 0.005)]
        open_invs = Invoice.search(open_dom)
        outstanding = sum(convert(i.amount_due, i.currency_id) for i in open_invs)
        overdue_dom = open_dom + [("due_date", "<", fields.Date.to_string(today))]
        overdue_invs = open_invs.filtered(lambda i: i.due_date and i.due_date < today)
        overdue = sum(convert(i.amount_due, i.currency_id) for i in overdue_invs)

        kpis = [
            {"key": "orders", "label": _("Orders"), "value": len(orders), "fmt": "int",
             "delta": self._delta(len(orders), len(prev_orders)) if prev else None,
             "sub": _("%s order value") % "{:,.0f}".format(o_val),
             "action": self._act("einv.v2.order", o_dom, _("Orders"))},
            {"key": "value", "label": _("Order Value"), "value": o_val, "fmt": "money",
             "delta": self._delta(o_val, prev_o_val) if prev else None,
             "sub": _("avg %s per order") % "{:,.0f}".format(o_val / len(orders) if orders else 0),
             "action": self._act("einv.v2.order", o_dom, _("Orders"))},
            {"key": "invoiced", "label": _("Invoiced"), "value": i_val, "fmt": "money",
             "delta": self._delta(i_val, prev_i_val) if prev else None,
             "sub": _("%s invoices") % len(invoices),
             "action": self._act("einv.v2.invoice", i_dom, _("Invoices"))},
            {"key": "collected", "label": _("Collected"), "value": p_val, "fmt": "money",
             "delta": self._delta(p_val, prev_p_val) if prev else None,
             "sub": _("%s%% of invoiced") % (round(p_val / i_val * 100) if i_val else 0),
             "action": self._act("einv.v2.payment", p_dom, _("Payments"))},
            {"key": "outstanding", "label": _("Outstanding"), "value": outstanding, "fmt": "money",
             "delta": None, "sub": _("%s open invoices, today") % len(open_invs),
             "action": self._act("einv.v2.invoice", open_dom, _("Open Invoices"))},
            {"key": "overdue", "label": _("Overdue"), "value": overdue, "fmt": "money", "delta": None,
             "status": "critical" if overdue > 0.005 else "good",
             "sub": _("%s invoices past due") % len(overdue_invs),
             "action": self._act("einv.v2.invoice", overdue_dom, _("Overdue Invoices"))},
        ]

        return {
            "period": {"key": period, "start": fields.Date.to_string(start) if start else False,
                       "end": fields.Date.to_string(end) if end else False,
                       "prev_start": fields.Date.to_string(prev_start) if prev else False,
                       "prev_end": fields.Date.to_string(prev_end) if prev else False},
            "kind": kind,
            "kinds": [{"key": k, "label": l} for k, l in ORDER_KIND],
            "currency": {"symbol": self.env.company.currency_id.symbol,
                         "name": self.env.company.currency_id.name,
                         "position": self.env.company.currency_id.position},
            "kpis": kpis,
            "trend": self._trend(end or today, kind_order, kind_rel, convert),
            "by_kind": self._by_kind(orders, convert, o_dom),
            "payment_split": self._payment_split(orders, convert, o_dom),
            "aging": self._aging(open_invs, open_dom, convert, today),
            "top_customers": self._top_customers(orders, convert, o_dom),
            "top_services": self._top_services(orders, convert),
            "renewals": self._renewals(today, kind_order),
            "aml": self._aml(),
            "gap": self._delivery("einv.v2.gap.assessment", "gap", start, end, today, convert),
            "project": self._delivery("einv.v2.project", "project", start, end, today, convert),
            "consultants": self._consultants(today),
            "recent": self._recent(),
            "api": self._api_health() if self.env.user.has_group("einvoicing_v2_order_rk.group_admin") else False,
            "generated_at": fields.Datetime.to_string(fields.Datetime.now()),
        }

    # ------------------------------------------------------------ sections
    def _trend(self, end, kind_order, kind_rel, convert):
        """Twelve months ending with the period's last month: ordered,
        invoiced and collected (one shared axis, all in company currency)."""
        last = end.replace(day=1)
        months = [last - relativedelta(months=11 - i) for i in range(12)]
        first, stop = months[0], last + relativedelta(months=1, days=-1)
        idx = {m: i for i, m in enumerate(months)}
        ordered, invoiced, collected = [0.0] * 12, [0.0] * 12, [0.0] * 12
        for o in self.env["einv.v2.order"].search([("status", "!=", "cancelled")] + kind_order
                                                  + self._order_date_dom(first, stop)):
            d = o.order_date or o.received_at.date()
            ordered[idx[d.replace(day=1)]] += convert(o.amount_total, o.currency_id)
        for i in self.env["einv.v2.invoice"].search([("status", "!=", "cancelled")] + kind_rel
                                                    + self._date_dom("invoice_date", first, stop)):
            invoiced[idx[i.invoice_date.replace(day=1)]] += convert(i.amount_total, i.currency_id)
        for p in self.env["einv.v2.payment"].search(kind_rel + self._date_dom("payment_date", first, stop)):
            collected[idx[p.payment_date.replace(day=1)]] += convert(p.amount, p.currency_id)
        return {
            "labels": [m.strftime("%b %y") for m in months],
            "months": [fields.Date.to_string(m) for m in months],
            "series": [
                {"key": "ordered", "label": _("Ordered"), "data": [round(v, 2) for v in ordered]},
                {"key": "invoiced", "label": _("Invoiced"), "data": [round(v, 2) for v in invoiced]},
                {"key": "collected", "label": _("Collected"), "data": [round(v, 2) for v in collected]},
            ],
        }

    def _by_kind(self, orders, convert, base_dom):
        res = []
        for key, label in ORDER_KIND:
            sub = orders.filtered(lambda o: o.kind == key)
            res.append({"key": key, "label": label, "count": len(sub),
                        "value": sum(convert(o.amount_total, o.currency_id) for o in sub),
                        "action": self._act("einv.v2.order", base_dom + [("kind", "=", key)],
                                            _("%s Orders") % label)})
        return res

    def _payment_split(self, orders, convert, base_dom):
        res = []
        for key, label in PAYMENT_STATUS:
            sub = orders.filtered(lambda o: o.payment_status == key)
            res.append({"key": key, "label": label, "count": len(sub),
                        "value": sum(convert(o.amount_total, o.currency_id) for o in sub),
                        "action": self._act("einv.v2.order", base_dom + [("payment_status", "=", key)],
                                            _("Orders: %s") % label)})
        return res

    def _aging(self, open_invs, open_dom, convert, today):
        buckets = {k: {"key": k, "label": l, "count": 0, "value": 0.0} for k, l in AGING}
        for inv in open_invs:
            days = (today - inv.due_date).days if inv.due_date else -1
            key = ("not_due" if days <= 0 else "1_30" if days <= 30 else "31_60" if days <= 60
                   else "61_90" if days <= 90 else "90p")
            buckets[key]["count"] += 1
            buckets[key]["value"] += convert(inv.amount_due, inv.currency_id)
        t = today

        def dom(key):
            ds = lambda n: fields.Date.to_string(t - timedelta(days=n))
            return open_dom + {
                "not_due": ["|", ("due_date", "=", False), ("due_date", ">=", fields.Date.to_string(t))],
                "1_30": [("due_date", "<", fields.Date.to_string(t)), ("due_date", ">=", ds(30))],
                "31_60": [("due_date", "<", ds(30)), ("due_date", ">=", ds(60))],
                "61_90": [("due_date", "<", ds(60)), ("due_date", ">=", ds(90))],
                "90p": [("due_date", "<", ds(90))],
            }[key]
        for key in buckets:
            buckets[key]["action"] = self._act("einv.v2.invoice", dom(key),
                                               _("Outstanding: %s") % buckets[key]["label"])
        return [buckets[k] for k, _l in AGING]

    def _top_customers(self, orders, convert, base_dom):
        agg = defaultdict(lambda: {"count": 0, "value": 0.0, "due": 0.0})
        for o in orders:
            name = o.customer_name or _("(no name)")
            agg[name]["count"] += 1
            agg[name]["value"] += convert(o.amount_total, o.currency_id)
            agg[name]["due"] += convert(o.amount_due, o.currency_id)
        rows = sorted(agg.items(), key=lambda kv: -kv[1]["value"])[:8]
        return [dict(v, name=n, action=self._act("einv.v2.order", base_dom + [("customer_name", "=", n)], n))
                for n, v in rows]

    def _top_services(self, orders, convert):
        agg = defaultdict(lambda: {"qty": 0.0, "value": 0.0, "orders": set()})
        for line in orders.line_ids:
            p = line.product_id
            key = (p.id, p.display_name or line.description or "-", p.code or "")
            agg[key]["qty"] += line.quantity
            agg[key]["value"] += convert(line.subtotal, line.order_id.currency_id)
            agg[key]["orders"].add(line.order_id.id)
        rows = sorted(agg.items(), key=lambda kv: -kv[1]["value"])[:8]
        return [{"name": k[1], "code": k[2], "qty": v["qty"], "value": v["value"], "count": len(v["orders"]),
                 "action": self._act("einv.v2.order", [("id", "in", list(v["orders"]))], k[1])}
                for k, v in rows]

    def _renewals(self, today, kind_order):
        """Subscriptions whose latest paid-for period ends in the next 90 days
        (or ended in the last 30 without a later period)."""
        Order = self.env["einv.v2.order"]
        orders = Order.search([("status", "!=", "cancelled"), ("period_end", "!=", False)])
        latest = {}
        for o in orders:
            key = o.subscription_ref or o.group_ref or o.name
            if key not in latest or o.period_end > latest[key].period_end:
                latest[key] = o
        rows, buckets = [], {"lapsed": 0, "d30": 0, "d60": 0, "d90": 0}
        for o in latest.values():
            days = (o.period_end - today).days
            if days < -30 or days > 90:
                continue
            bucket = "lapsed" if days < 0 else "d30" if days <= 30 else "d60" if days <= 60 else "d90"
            buckets[bucket] += 1
            rows.append({"order": o.name, "id": o.id, "customer": o.customer_name or "-",
                         "subscription": o.subscription_ref or o.group_ref or "-",
                         "period_end": fields.Date.to_string(o.period_end), "days": days, "bucket": bucket})
        rows.sort(key=lambda r: r["days"])
        ids = [r["id"] for r in rows]
        return {"buckets": buckets, "rows": rows[:10], "total": len(rows),
                "action": self._act("einv.v2.order", [("id", "in", ids)], _("Renewals Due"))}

    def _aml(self):
        Review = self.env["einv.v2.aml.request"]
        res = {}
        for state in ("pending", "accepted", "bypassed"):
            dom = [("state", "=", state)]
            res[state] = {"count": Review.search_count(dom),
                          "action": self._act("einv.v2.aml.request", dom, _("AML Requests"))}
        oldest = Review.search([("state", "=", "pending")], order="create_date asc", limit=1)
        res["oldest_days"] = (fields.Datetime.now() - oldest.create_date).days if oldest else None
        return res

    def _delivery(self, model, kind, start, end, today, convert):
        Model = self.env[model]
        Stage = self.env["einv.v2.delivery.stage"]
        sold = [("status", "=", "sold")]
        open_dom = sold + [("stage_id.is_done", "=", False)]
        records = Model.search(sold)
        stages = []
        for st in Stage.search([("applies_to", "in", (kind, "both"))]):
            sub = records.filtered(lambda r: r.stage_id == st)
            stages.append({"id": st.id, "label": st.name, "code": st.code, "done": st.is_done,
                           "count": len(sub),
                           "action": self._act(model, sold + [("stage_id", "=", st.id)], st.name,
                                               ["kanban", "list", "form"])})
        open_recs = records.filtered(lambda r: not r.stage_id.is_done)
        done = records.filtered(lambda r: r.stage_id.is_done)
        durations = [(r.completed_date - r.received_at.date()).days for r in done
                     if r.completed_date and r.received_at]
        overdue_dom = open_dom + [("target_date", "<", fields.Date.to_string(today))]
        new_dom = self._dt_dom("received_at", start, end)
        res = {
            "total": len(records),
            "open": {"count": len(open_recs), "action": self._act(model, open_dom, _("Open"),
                                                                     ["kanban", "list", "form"])},
            "delivered": {"count": len(done), "action": self._act(model, sold + [("stage_id.is_done", "=", True)],
                                                                   _("Delivered"))},
            "unassigned": {"count": len(open_recs.filtered(lambda r: not r.consultant_id)),
                           "action": self._act(model, open_dom + [("consultant_id", "=", False)], _("Unassigned"))},
            "overdue": {"count": len(open_recs.filtered(lambda r: r.target_date and r.target_date < today)),
                        "action": self._act(model, overdue_dom, _("Overdue"))},
            "cancelled": {"count": Model.search_count([("status", "=", "cancelled")]),
                          "action": self._act(model, [("status", "=", "cancelled")], _("Cancelled"))},
            "new_in_period": {"count": Model.search_count(new_dom),
                              "action": self._act(model, new_dom, _("Received in period"))},
            "avg_days": round(sum(durations) / len(durations), 1) if durations else None,
            "value": sum(convert(r.service_subtotal, r.currency_id) for r in records),
            "stages": stages,
        }
        if kind == "project":
            erp = []
            for key, label in Model._fields["erp_system"].selection:
                sub = records.filtered(lambda r: r.erp_system == key)
                erp.append({"key": key, "label": label, "count": len(sub),
                            "open": len(sub.filtered(lambda r: not r.stage_id.is_done)),
                            "action": self._act(model, sold + [("erp_system", "=", key)], label,
                                                ["kanban", "list", "form"])})
            res["erp"] = erp
        return res

    def _consultants(self, today):
        agg = defaultdict(lambda: {"gap": 0, "project": 0, "overdue": 0, "delivered": 0})
        names = {}
        for model, key in (("einv.v2.gap.assessment", "gap"), ("einv.v2.project", "project")):
            for r in self.env[model].search([("status", "=", "sold")]):
                uid = r.consultant_id.id or 0
                names[uid] = r.consultant_id.name or _("Unassigned")
                if r.stage_id.is_done:
                    agg[uid]["delivered"] += 1
                    continue
                agg[uid][key] += 1
                if r.target_date and r.target_date < today:
                    agg[uid]["overdue"] += 1
        rows = [dict(v, id=uid, name=names[uid], open=v["gap"] + v["project"]) for uid, v in agg.items()]
        rows.sort(key=lambda r: (r["id"] == 0, -r["open"], r["name"]))
        return rows[:10]

    def _recent(self):
        events = []
        for o in self.env["einv.v2.order"].search([], order="received_at desc", limit=8):
            events.append({"when": o.received_at, "type": "order", "icon": "fa-shopping-cart",
                           "title": _("Order %s") % o.name, "sub": "%s - %s" % (
                               dict(ORDER_KIND).get(o.kind), o.customer_name or "-"),
                           "model": "einv.v2.order", "id": o.id})
        for i in self.env["einv.v2.invoice"].search([], order="received_at desc", limit=8):
            events.append({"when": i.received_at, "type": "invoice", "icon": "fa-file-text-o",
                           "title": _("Invoice %s") % i.name, "sub": i.customer_name or "-",
                           "model": "einv.v2.invoice", "id": i.id})
        for p in self.env["einv.v2.payment"].search([], order="received_at desc", limit=8):
            events.append({"when": p.received_at, "type": "reversal" if p.is_reversal else "payment",
                           "icon": "fa-undo" if p.is_reversal else "fa-money",
                           "title": (_("Reversal on %s") if p.is_reversal else _("Payment on %s")) % p.invoice_id.name,
                           "sub": "{:,.2f} {}".format(p.amount, p.currency_id.name or ""),
                           "model": "einv.v2.payment", "id": p.id})
        for model, icon, label in (("einv.v2.gap.assessment", "fa-search", _("Gap assessment")),
                                   ("einv.v2.project", "fa-plug", _("Project"))):
            for r in self.env[model].search([], order="received_at desc", limit=5):
                events.append({"when": r.received_at, "type": "delivery", "icon": icon,
                               "title": "%s %s" % (label, r.name), "sub": r.entity_legal_name or "-",
                               "model": model, "id": r.id})
        events = [e for e in events if e["when"]]
        events.sort(key=lambda e: e["when"], reverse=True)
        for e in events:
            e["when"] = fields.Datetime.to_string(e["when"])
        return events[:12]

    def _api_health(self):
        Log = self.env["einv.v2.api.log"].sudo()
        now = fields.Datetime.now()
        day_ago = fields.Datetime.to_string(now - timedelta(hours=24))
        calls = Log.search_count([("create_date", ">=", day_ago)])
        errors = Log.search_count([("create_date", ">=", day_ago), ("success", "=", False)])
        last_ok = Log.search([("success", "=", True)], order="create_date desc", limit=1)
        last_err = Log.search([("success", "=", False)], order="create_date desc", limit=1)
        days = []
        for n in range(13, -1, -1):
            d = (now - timedelta(days=n)).date()
            dom = self._dt_dom("create_date", d, d)
            days.append({"label": d.strftime("%d %b"), "calls": Log.search_count(dom),
                         "errors": Log.search_count(dom + [("success", "=", False)])})
        return {
            "calls_24h": calls, "errors_24h": errors,
            "error_rate": round(errors / calls * 100, 1) if calls else 0,
            "last_ok": fields.Datetime.to_string(last_ok.create_date) if last_ok else False,
            "last_error": {"when": fields.Datetime.to_string(last_err.create_date), "endpoint": last_err.endpoint,
                           "status": last_err.status_code, "message": (last_err.error or "")[:160]}
            if last_err else False,
            "days": days,
            "action": self._act("einv.v2.api.log", [("create_date", ">=", day_ago)], _("API calls, 24h")),
            "errors_action": self._act("einv.v2.api.log", [("create_date", ">=", day_ago), ("success", "=", False)],
                                       _("API errors, 24h")),
        }

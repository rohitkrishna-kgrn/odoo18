/** @odoo-module **/
import { Component, onWillStart, onWillUnmount, useEffect, useRef, useState } from "@odoo/owl";
import { loadBundle } from "@web/core/assets";
import { _t } from "@web/core/l10n/translation";
import { deserializeDate, deserializeDateTime, formatDate, formatDateTime } from "@web/core/l10n/dates";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

/**
 * Einvoicing V2 dashboard (data: einv.v2.dashboard.get_dashboard_data).
 *
 * Every figure opens the rows behind it: the server sends each one its model + domain.
 * Colours come from the validated dataviz palette (light surface, run through
 * validate_palette.js): series 1-3 blue / orange / aqua pass CVD and normal-vision
 * checks; orange and aqua are under 3:1 contrast, so every chart has a legend, its
 * figures in a table view, and tooltips. Status colours always come with an icon + label.
 */
const SERIES = ["#257de0", "#f47230", "#00b894"];
const BLUE = SERIES[0];
const BLUE_HOVER = "#1b64be";
const CRITICAL = "#dc3c3d";
const INK = "#191919";
const INK_2 = "#666666";
const GRID = "#e7e7e7";
const BASELINE = "#c2c2c2";
const FONT = { family: "system-ui, -apple-system, 'Segoe UI', sans-serif", size: 11 };
const AUTO_REFRESH_MS = 120000;

const PERIODS = [
    ["month", _t("This month")],
    ["last_month", _t("Last month")],
    ["30d", _t("30 days")],
    ["quarter", _t("This quarter")],
    ["year", _t("This year")],
    ["last_year", _t("Last year")],
    ["all", _t("All time")],
];

const KIND_COLOR = {
    onboarding: "#257de0",
    renewal: "#f47230",
    pack: "#00b894",
    upgrade: "#f2a600",
    migration: "#ee7fac",
};
const PAYMENT_META = {
    paid: { icon: "fa-check-circle", cls: "o_ev2_st_good" },
    partial: { icon: "fa-adjust", cls: "o_ev2_st_warning" },
    not_paid: { icon: "fa-circle-o", cls: "o_ev2_st_none" },
};

/** Prints each bar's value past its tip, in text ink. */
const tipLabels = (format) => ({
    id: "ev2TipLabels",
    afterDatasetsDraw(chart) {
        const { ctx } = chart;
        const horizontal = chart.options.indexAxis === "y";
        ctx.save();
        ctx.font = "600 11px " + FONT.family;
        ctx.fillStyle = INK;
        chart.getDatasetMeta(0).data.forEach((bar, i) => {
            const value = chart.data.datasets[0].data[i];
            if (!value) {
                return;
            }
            const text = format(value);
            if (horizontal) {
                ctx.textAlign = "left";
                ctx.textBaseline = "middle";
                ctx.fillText(text, bar.x + 6, bar.y);
            } else {
                ctx.textAlign = "center";
                ctx.textBaseline = "bottom";
                ctx.fillText(text, bar.x, bar.y - 4);
            }
        });
        ctx.restore();
    },
});

/** A vertical hairline under the hovered month (crosshair for the trend lines). */
const crosshair = {
    id: "ev2Crosshair",
    afterDatasetsDraw(chart) {
        const active = chart.tooltip && chart.tooltip.getActiveElements();
        if (!active || !active.length) {
            return;
        }
        const x = active[0].element.x;
        const { top, bottom } = chart.chartArea;
        const ctx = chart.ctx;
        ctx.save();
        ctx.strokeStyle = BASELINE;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(x, top);
        ctx.lineTo(x, bottom);
        ctx.stroke();
        ctx.restore();
    },
};

export class EinvV2Dashboard extends Component {
    static template = "einvoicing_v2_order_rk.Dashboard";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.periods = PERIODS;
        this.kindColor = KIND_COLOR;
        this.paymentMeta = PAYMENT_META;
        this.series = SERIES;
        this.state = useState({
            data: null,
            error: false,
            loading: false,
            period: "year",
            dateFrom: "",
            dateTo: "",
            kind: "",
            autoRefresh: true,
            trendTable: false,
        });
        this.charts = [];
        this.trendRef = useRef("trendChart");
        this.agingRef = useRef("agingChart");
        this.apiRef = useRef("apiChart");

        onWillStart(async () => {
            try {
                await loadBundle("web.chartjs_lib");
            } catch (error) {
                this.state.error = _t("Could not load the chart library: %s", error.message);
            }
            await this.load();
        });
        this.timer = setInterval(() => {
            if (this.state.autoRefresh && !document.hidden && !this.state.loading) {
                this.load(true);
            }
        }, AUTO_REFRESH_MS);
        onWillUnmount(() => clearInterval(this.timer));
        useEffect(
            () => {
                this.renderCharts();
                return () => this.destroyCharts();
            },
            () => [this.state.data, this.state.trendTable]
        );
    }

    get data() {
        return this.state.data;
    }

    async load(silent = false) {
        if (!silent) {
            this.state.loading = true;
        }
        try {
            this.state.data = await this.orm.call("einv.v2.dashboard", "get_dashboard_data", [], {
                period: this.state.period,
                date_from: this.state.dateFrom || false,
                date_to: this.state.dateTo || false,
                kind: this.state.kind || false,
            });
            this.state.error = false;
        } catch (error) {
            this.state.error =
                (error.data && error.data.message) || error.message || _t("Could not load the dashboard.");
        } finally {
            this.state.loading = false;
        }
    }

    // ------------------------------------------------------------- filters
    setPeriod(key) {
        this.state.period = key;
        this.state.dateFrom = "";
        this.state.dateTo = "";
        this.load();
    }
    onDateChange(which, ev) {
        this.state[which] = ev.target.value;
        if (this.state.dateFrom || this.state.dateTo) {
            this.state.period = "custom";
            this.load();
        }
    }
    onKindChange(ev) {
        this.state.kind = ev.target.value;
        this.load();
    }
    toggleAuto() {
        this.state.autoRefresh = !this.state.autoRefresh;
    }
    toggleTrendTable() {
        this.state.trendTable = !this.state.trendTable;
    }
    get periodLabel() {
        const p = this.data.period;
        if (!p.start) {
            return _t("All time");
        }
        return this.fmtDate(p.start) + " - " + this.fmtDate(p.end);
    }
    get kindLabel() {
        const kind = this.data.kinds.find((k) => k.key === this.state.kind);
        return kind ? kind.label : "";
    }
    get compareLabel() {
        const p = this.data.period;
        return p.prev_start ? _t("vs %s - %s", this.fmtDate(p.prev_start), this.fmtDate(p.prev_end)) : "";
    }

    // ------------------------------------------------------------- formats
    fmtInt(v) {
        return (v || 0).toLocaleString("en-US");
    }
    fmtMoney(v, compact = false) {
        const n = v || 0;
        let text;
        if (compact && Math.abs(n) >= 1e6) {
            text = (n / 1e6).toFixed(Math.abs(n) >= 1e7 ? 1 : 2) + "M";
        } else if (compact && Math.abs(n) >= 1e4) {
            text = (n / 1e3).toFixed(Math.abs(n) >= 1e5 ? 0 : 1) + "K";
        } else {
            text = n.toLocaleString("en-US", { maximumFractionDigits: compact ? 0 : 2 });
        }
        const cur = this.data.currency;
        return cur.position === "after" ? text + " " + cur.symbol : cur.symbol + " " + text;
    }
    fmtKpi(kpi) {
        return kpi.fmt === "money" ? this.fmtMoney(kpi.value, true) : this.fmtInt(kpi.value);
    }
    fmtKpiFull(kpi) {
        return kpi.fmt === "money" ? this.fmtMoney(kpi.value) : this.fmtInt(kpi.value);
    }
    fmtDate(v) {
        return v ? formatDate(deserializeDate(v)) : "";
    }
    fmtDateTime(v) {
        return v ? formatDateTime(deserializeDateTime(v)) : "";
    }
    ago(v) {
        if (!v) {
            return "";
        }
        const mins = Math.round((Date.now() - deserializeDateTime(v).toJSDate().getTime()) / 60000);
        if (mins < 1) {
            return _t("just now");
        }
        if (mins < 60) {
            return _t("%s min ago", mins);
        }
        if (mins < 1440) {
            return _t("%s h ago", Math.round(mins / 60));
        }
        return _t("%s d ago", Math.round(mins / 1440));
    }
    deltaText(d) {
        return (d > 0 ? "+" : "") + d.toFixed(Math.abs(d) >= 10 ? 0 : 1) + "%";
    }
    deltaClass(d) {
        return d > 0 ? "o_ev2_delta_up" : d < 0 ? "o_ev2_delta_down" : "o_ev2_delta_flat";
    }
    deltaIcon(d) {
        return d > 0 ? "fa-arrow-up" : d < 0 ? "fa-arrow-down" : "fa-minus";
    }
    renewalWhen(days) {
        if (days < 0) {
            return _t("Lapsed %s d ago", -days);
        }
        return days === 0 ? _t("Today") : _t("In %s days", days);
    }

    // ------------------------------------------------------------- geometry
    pct(part, whole) {
        return whole ? Math.round((part * 100) / whole) : 0;
    }
    widthStyle(part, whole) {
        const pct = whole ? Math.max((part * 100) / whole, part ? 2 : 0) : 0;
        return "width: " + pct.toFixed(1) + "%";
    }
    segStyle(value, color) {
        return "flex-grow: " + value + "; background: " + color + ";";
    }
    swatch(color) {
        return "background: " + color + ";";
    }
    segLabel(part, whole) {
        const pct = this.pct(part, whole);
        return pct >= 12 ? pct + "%" : "";
    }
    sum(rows, key) {
        return rows.reduce((acc, r) => acc + (r[key] || 0), 0);
    }
    max(rows, key) {
        return Math.max(1, ...rows.map((r) => r[key] || 0));
    }
    get kindSegments() {
        return this.data.by_kind.filter((k) => k.value > 0);
    }
    get paymentTotal() {
        return this.sum(this.data.payment_split, "value");
    }
    stageMax(block) {
        return this.max(block.stages, "count");
    }
    get erpMax() {
        return this.max(this.data.project.erp, "count");
    }
    get consultantMax() {
        return this.max(this.data.consultants, "open");
    }
    trendTotal(series) {
        return series.data.reduce((a, b) => a + b, 0);
    }

    // ------------------------------------------------------------- actions
    open(spec) {
        if (!spec) {
            return;
        }
        const views = (spec.views || ["list", "form"]).map((v) => [false, v]);
        this.action.doAction({
            type: "ir.actions.act_window",
            name: spec.name,
            res_model: spec.model,
            domain: spec.domain,
            views,
            target: "current",
            context: { create: false },
        });
    }
    openRecord(model, id) {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: model,
            res_id: id,
            views: [[false, "form"]],
            target: "current",
        });
    }
    openMonth(index) {
        const start = this.data.trend.months[index];
        const d = new Date(start + "T00:00:00");
        const end = new Date(d.getFullYear(), d.getMonth() + 1, 0);
        const endStr = end.getFullYear() + "-" + String(end.getMonth() + 1).padStart(2, "0") + "-"
            + String(end.getDate()).padStart(2, "0");
        const domain = [["status", "!=", "cancelled"], ["invoice_date", ">=", start], ["invoice_date", "<=", endStr]];
        if (this.state.kind) {
            domain.push(["order_id.kind", "=", this.state.kind]);
        }
        this.open({ model: "einv.v2.invoice", domain, name: _t("Invoices, %s", this.data.trend.labels[index]) });
    }
    openConsultant(row) {
        const domain = [["status", "=", "sold"], ["stage_id.is_done", "=", false],
            ["consultant_id", "=", row.id || false]];
        this.open({ model: "einv.v2.project", domain, name: row.name, views: ["kanban", "list", "form"] });
    }
    openConsultantGap(row) {
        const domain = [["status", "=", "sold"], ["stage_id.is_done", "=", false],
            ["consultant_id", "=", row.id || false]];
        this.open({ model: "einv.v2.gap.assessment", domain, name: row.name, views: ["kanban", "list", "form"] });
    }

    // ------------------------------------------------------------- charts
    destroyCharts() {
        this.charts.forEach((c) => c.destroy());
        this.charts = [];
    }
    baseOptions() {
        return {
            responsive: true,
            maintainAspectRatio: false,
            animation: { duration: 250 },
            plugins: {
                legend: { display: false },
                tooltip: {
                    backgroundColor: "#ffffff",
                    borderColor: GRID,
                    borderWidth: 1,
                    titleColor: INK,
                    bodyColor: INK_2,
                    titleFont: { ...FONT, weight: "600" },
                    bodyFont: FONT,
                    padding: 10,
                    boxPadding: 4,
                    usePointStyle: true,
                },
            },
            scales: {
                x: {
                    grid: { display: false },
                    border: { color: BASELINE },
                    ticks: { color: INK_2, font: FONT },
                },
                y: {
                    beginAtZero: true,
                    grid: { color: GRID },
                    border: { display: false },
                    ticks: { color: INK_2, font: FONT, maxTicksLimit: 5 },
                },
            },
        };
    }
    renderCharts() {
        if (!this.data || typeof Chart === "undefined") {
            return;
        }
        const money = (v) => this.fmtMoney(v, true);
        const moneyFull = (v) => this.fmtMoney(v);

        // Trend: three series on one money axis, crosshair + index tooltip.
        if (this.trendRef.el && !this.state.trendTable) {
            const t = this.data.trend;
            const options = this.baseOptions();
            options.interaction = { mode: "index", intersect: false };
            options.scales.y.ticks.callback = money;
            options.plugins.tooltip.callbacks = {
                label: (ctx) => " " + ctx.dataset.label + ": " + moneyFull(ctx.raw),
            };
            options.onClick = (ev, els) => els.length && this.openMonth(els[0].index);
            options.onHover = (ev, els) => (ev.native.target.style.cursor = els.length ? "pointer" : "default");
            this.charts.push(new Chart(this.trendRef.el, {
                type: "line",
                data: {
                    labels: t.labels,
                    datasets: t.series.map((s, i) => ({
                        label: s.label,
                        data: s.data,
                        borderColor: SERIES[i],
                        backgroundColor: SERIES[i],
                        borderWidth: 2,
                        cubicInterpolationMode: "monotone", // smooth without dipping below zero
                        pointRadius: 0,
                        pointHoverRadius: 5,
                        pointHoverBorderWidth: 2,
                        pointHoverBorderColor: "#ffffff",
                        pointStyle: "circle",
                    })),
                },
                options,
                plugins: [crosshair],
            }));
        }

        // Aging: one series (amount outstanding), ordered buckets.
        if (this.agingRef.el) {
            const rows = this.data.aging;
            const options = this.baseOptions();
            options.indexAxis = "y";
            options.layout = { padding: { right: 70 } };
            options.scales.x = {
                beginAtZero: true, grid: { color: GRID }, border: { display: false },
                ticks: { color: INK_2, font: FONT, maxTicksLimit: 4, callback: money },
            };
            options.scales.y = { grid: { display: false }, border: { color: BASELINE },
                ticks: { color: INK, font: FONT } };
            options.plugins.tooltip.callbacks = {
                label: (ctx) => " " + moneyFull(ctx.raw) + "  ·  " + _t("%s invoices", rows[ctx.dataIndex].count),
            };
            options.onClick = (ev, els) => els.length && this.open(rows[els[0].index].action);
            options.onHover = (ev, els) => (ev.native.target.style.cursor = els.length ? "pointer" : "default");
            this.charts.push(new Chart(this.agingRef.el, {
                type: "bar",
                data: {
                    labels: rows.map((r) => r.label),
                    datasets: [{
                        data: rows.map((r) => Math.round(r.value * 100) / 100),
                        backgroundColor: BLUE,
                        hoverBackgroundColor: BLUE_HOVER,
                        maxBarThickness: 18,
                        borderRadius: 4,
                        borderSkipped: "start",
                    }],
                },
                options,
                plugins: [tipLabels(money)],
            }));
        }

        // API: successful vs failed calls per day (failed = critical status, with legend + icon).
        if (this.apiRef.el && this.data.api) {
            const days = this.data.api.days;
            const options = this.baseOptions();
            options.interaction = { mode: "index", intersect: false };
            options.scales.x.stacked = true;
            options.scales.y.stacked = true;
            options.scales.y.ticks.precision = 0;
            this.charts.push(new Chart(this.apiRef.el, {
                type: "bar",
                data: {
                    labels: days.map((d) => d.label),
                    datasets: [
                        { label: _t("Succeeded"), data: days.map((d) => d.calls - d.errors), backgroundColor: BLUE,
                          maxBarThickness: 14, borderRadius: 2, borderSkipped: "start",
                          borderColor: "#ffffff", borderWidth: { top: 2 } },
                        { label: _t("Failed"), data: days.map((d) => d.errors), backgroundColor: CRITICAL,
                          maxBarThickness: 14, borderRadius: 2, borderColor: "#ffffff", borderWidth: { top: 2 } },
                    ],
                },
                options,
            }));
        }
    }
}

registry.category("actions").add("einv_v2.dashboard", EinvV2Dashboard);

/** @odoo-module **/
import { Component, onMounted, onPatched, onWillStart, useEffect, useExternalListener, useRef, useState } from "@odoo/owl";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { sprintf } from "@web/core/utils/strings";

/**
 * Consolidated Sheet (batch > Consolidated Sheet, Calculated payroll): every employee of the payroll
 * in one spreadsheet, laid out like Excel - column letters, row numbers, gridlines, frozen headings
 * and employee columns, name box + formula bar, keyboard editing, range selection, copy / paste with
 * Excel (tab-separated), undo, totals and a status bar. Columns and values: payroll.country.batch
 * sheet_data(); Save as Draft per row / Save All: sheet_save(); Submit for Approval: sheet_submit().
 * Typed values are kept as typed (no checks); unsaved cells are yellow.
 */
const MONEY = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const NUMERIC = new Set(["money", "days", "hours", "int"]);
// typed attendance / leave -> Loss of Pay Days follows them (payroll.country.line._policy_lop_days)
const LOP_SOURCES = ["working_days", "present_days", "paid_leave_days", "unpaid_leave_days",
    "late_deduct_days", "unpaid_weekly_off_days"];
// India, Loss of Pay Reduces the Monthly CTC: shown from Monthly CTC / days x LOP days while typing
const LOP_CTC_KEYS = new Set(["lop_ctc_amount", "lop_adjusted_ctc"]);
const LOP_PREVIEW = new Set(["lop_days", "paid_days", "absent_lop_days", "lop_amount"]);
// Closing balance not typed itself = opening figure - Availed (payroll.country.line LEAVE_CLOSING)
const LEAVE_CLOSING = { leave_closing: "leave_availed", sick_closing: "sick_availed",
    sick_half_closing: "sick_half_availed" };
const TOTAL_KEYS = new Set(["gross", "total_deductions", "net"]);
const KEY_WIDTH = {
    employee_code: 100, employee_name: 210, company_name: 190, job_name: 160,
    bank_account: 160, bank_iban: 220, payslip_ref: 130, payslip_check: 260,
};
const KIND_WIDTH = { text: 130, date: 108, days: 90, hours: 90, int: 90, bool: 90, money: 120 };
const ROWNUM_WIDTH = 46;
const ACTION_WIDTH = 170;
const FROZEN = 2;            // Employee No. + Employee Name stay on screen when scrolling right
const HEADER_ROWS = 2;       // sheet row 1 = groups, row 2 = headings, employees from row 3
const PAGE = 15;

const round2 = (v) => Math.round(((Number(v) || 0) + Number.EPSILON) * 100) / 100;
const pad = (n) => (n < 10 ? "0" : "") + n;

function colLetter(index) {
    let s = "";
    let n = index + 1;
    while (n > 0) {
        const m = (n - 1) % 26;
        s = String.fromCharCode(65 + m) + s;
        n = Math.floor((n - 1) / 26);
    }
    return s;
}

export class PayrollSheet extends Component {
    static template = "om_hr_payroll_extended_gk.PayrollSheet";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.dialog = useService("dialog");
        this.actionService = useService("action");
        const action = this.props.action || {};
        this.batchId = (action.params && action.params.batch_id) || (action.context && action.context.active_id);
        this.gridRef = useRef("grid");
        this.editorRef = useRef("cellEditor");
        this.state = useState({
            loading: true,
            data: null,
            edits: {},                    // {row id: {field: typed value}} not saved yet
            active: { r: 0, c: 0 },       // the active cell (name box, editing)
            focus: { r: 0, c: 0 },        // other corner of the selected range
            editing: null,                // {r, c, value, mode: 'enter' | 'edit', inFormula}
            busy: false,
            status: "",
        });
        this.undoStack = [];
        this.dragging = false;
        this.scrollPending = false;

        onWillStart(() => this.load());
        onMounted(() => this.focusGrid());
        onPatched(() => {
            if (this.scrollPending && this.gridRef.el) {
                this.scrollPending = false;
                const cell = this.gridRef.el.querySelector(".o_pcs_focus");
                if (cell) {
                    cell.scrollIntoView({ block: "nearest", inline: "nearest" });
                }
            }
        });
        useEffect(
            (editing) => {
                const el = this.editorRef.el;
                if (editing && !editing.inFormula && el && document.activeElement !== el) {
                    el.focus();
                    const n = el.value.length;
                    el.setSelectionRange(n, n);
                }
            },
            () => [this.state.editing]
        );
        useExternalListener(window, "mouseup", () => (this.dragging = false));
        useExternalListener(document, "copy", (ev) => this.onCopy(ev));
        useExternalListener(document, "paste", (ev) => this.onPaste(ev));
    }

    // ------------------------------------------------------------------ data
    async load() {
        const data = await this.orm.call("payroll.country.batch", "sheet_data", [[this.batchId]]);
        this.setData(data);
        this.state.loading = false;
    }

    setData(data) {
        this.state.data = data;
        const lastR = Math.max(data.rows.length - 1, 0);
        const lastC = Math.max(data.columns.length - 1, 0);
        for (const p of [this.state.active, this.state.focus]) {
            p.r = Math.min(p.r, lastR);
            p.c = Math.min(p.c, lastC);
        }
    }

    get rows() {
        return this.state.data ? this.state.data.rows : [];
    }
    get columns() {
        return this.state.data ? this.state.data.columns : [];
    }
    get batch() {
        return this.state.data ? this.state.data.batch : {};
    }
    get dirtyCount() {
        return Object.keys(this.state.edits).length;
    }
    isDirtyRow(row) {
        return Boolean(this.state.edits[row.id]);
    }

    /** Value shown for a cell: the typed one, else the saved one; totals follow typed cells. */
    cellValue(row, key) {
        const ed = this.state.edits[row.id];
        if (ed && key in ed) {
            return ed[key];
        }
        const v = row.values;
        if (!ed) {
            return v[key];
        }
        if (key === "payslip_check") {
            return _t("Save as Draft to check");
        }
        if (key in LEAVE_CLOSING && this.isPreview(row, key, ed)) {
            const opening = key === "leave_closing" ? this.cellValue(row, "leave_accrued") : row.entitled[key];
            return round2((Number(opening) || 0) - (Number(this.cellValue(row, LEAVE_CLOSING[key])) || 0));
        }
        if (key === "paid_days") {
            return Math.max(round2(this.cellValue(row, "working_days") - this.cellValue(row, "lop_days")), 0);
        }
        if (LOP_PREVIEW.has(key) && this.lopFollows(ed)) {
            const p = this.lopPolicy(row);
            if (key === "lop_days") {
                return p.lop;
            }
            if (key === "absent_lop_days") {
                return p.absentLop;
            }
        }
        if (key === "lop_amount" && this.isPreview(row, key, ed)) {
            const total = Number(this.cellValue(row, "total_days")) || 0;
            if (row.lop_in_ctc) {
                // India: LOP comes off the Monthly CTC the salary is split from, no Loss of Pay deduction
                return round2(row.sick_deduction);
            }
            return total ? round2(row.wage / total * this.cellValue(row, "lop_days") + row.sick_deduction) : 0;
        }
        if (LOP_CTC_KEYS.has(key) && row.lop_in_ctc && this.isPreview(row, key, ed)) {
            const total = Number(this.cellValue(row, "total_days")) || 0;
            const lop = total ? round2(Math.min(row.ctc / total * this.cellValue(row, "lop_days"), row.ctc)) : 0;
            return key === "lop_ctc_amount" ? lop : round2(row.ctc - lop);
        }
        if (key === "gross") {
            return round2(v.gross + this.delta(row, "Earnings"));
        }
        if (key === "total_deductions") {
            return round2(v.total_deductions + this.delta(row, "Deductions"));
        }
        if (key === "net") {
            return round2(v.net + this.delta(row, "Earnings") - this.delta(row, "Deductions"));
        }
        return v[key];
    }

    delta(row, group) {
        let d = 0;
        for (const col of this.columns) {
            if (col.group === group && col.kind === "money" && !TOTAL_KEYS.has(col.key)) {
                d += (Number(this.cellValue(row, col.key)) || 0) - (Number(row.values[col.key]) || 0);
            }
        }
        return d;
    }

    /** Unsaved figure worked out on screen from typed cells (yellow like them). */
    isPreview(row, key, ed) {
        if (key in LEAVE_CLOSING) {
            return LEAVE_CLOSING[key] in ed || (key === "leave_closing" && "leave_accrued" in ed);
        }
        if (LOP_CTC_KEYS.has(key)) {
            return Boolean(row.lop_in_ctc) && ("lop_days" in ed || "total_days" in ed || this.lopFollows(ed));
        }
        if (key === "lop_amount") {
            return !row.lop_manual && ("lop_days" in ed || "total_days" in ed || this.lopFollows(ed));
        }
        return (key === "paid_days" && ("lop_days" in ed || "working_days" in ed || this.lopFollows(ed)))
            || (LOP_PREVIEW.has(key) && this.lopFollows(ed));
    }

    /** Attendance / leave typed (and Loss of Pay Days not typed after them): LOP follows them. */
    lopFollows(ed) {
        return Boolean(ed) && !("lop_days" in ed) && LOP_SOURCES.some((k) => k in ed);
    }

    /** Loss of Pay Days = Late Login + Unpaid Leave + Absent Without Leave + Unpaid Weekly Offs. */
    lopPolicy(row) {
        const n = (k) => Number(this.cellValue(row, k)) || 0;
        const unpaid = Math.max(n("unpaid_leave_days"), 0);
        const absent = Math.max(round2(n("working_days") - n("present_days") - n("paid_leave_days")), 0);
        const absentLop = this.batch.absent_is_lop ? round2(Math.max(absent - unpaid, 0)) : 0;
        const lop = round2(Math.max(n("late_deduct_days"), 0) + unpaid + absentLop
            + Math.max(n("unpaid_weekly_off_days"), 0));
        return { lop, absentLop };
    }

    // ------------------------------------------------------------------ display
    formatValue(kind, value) {
        if (kind === "money") {
            return MONEY.format(Number(value) || 0);
        }
        if (kind === "days" || kind === "hours") {
            return `${round2(value)}`;
        }
        if (kind === "int") {
            return `${Math.round(Number(value) || 0)}`;
        }
        if (kind === "bool") {
            return value ? _t("Yes") : _t("No");
        }
        if (kind === "date") {
            if (!value) {
                return "";
            }
            const [y, m, d] = value.split("-");
            return `${d}/${m}/${y}`;
        }
        return value || "";
    }

    display(row, col) {
        return this.formatValue(col.kind, this.cellValue(row, col.key));
    }

    /** Cell content as typed (editing, copy): plain numbers, DD/MM/YYYY dates. */
    rawText(r, c) {
        const row = this.rows[r];
        const col = this.columns[c];
        if (!row || !col) {
            return "";
        }
        const value = this.cellValue(row, col.key);
        if (NUMERIC.has(col.kind)) {
            return `${round2(value)}`;
        }
        return this.formatValue(col.kind, value);
    }

    letter(c) {
        return colLetter(c);
    }
    rowNumber(r) {
        return r + HEADER_ROWS + 1;
    }
    get totalRowNumber() {
        return this.rows.length + HEADER_ROWS + 1;
    }
    /** Empty sheet rows under the totals, as in Excel. */
    get fillerRows() {
        const n = Math.max(12, 32 - this.rows.length);
        const first = this.totalRowNumber + 1;
        return Array.from({ length: n }, (_v, i) => first + i);
    }
    get nameBox() {
        const { r, c } = this.state.active;
        const range = this.range;
        if (this.dragging && (range.r2 > range.r1 || range.c2 > range.c1)) {
            return `${range.r2 - range.r1 + 1}R x ${range.c2 - range.c1 + 1}C`;
        }
        return this.rows.length ? `${colLetter(c)}${this.rowNumber(r)}` : "";
    }
    get groupSpans() {
        const spans = [];
        this.columns.forEach((col, c) => {
            const last = spans[spans.length - 1];
            // a heading never spans the freeze line: the frozen part stays, the rest scrolls under it
            if (last && last.label === col.group && c !== FROZEN) {
                last.span += 1;
            } else {
                spans.push({ label: col.group, span: 1, start: c });
            }
        });
        return spans;
    }

    colWidth(c) {
        const col = this.columns[c];
        return KEY_WIDTH[col.key] || KIND_WIDTH[col.kind] || 120;
    }
    /** Fixed sheet width (row numbers + columns + Save as Draft): no column grows with its text. */
    get tableStyle() {
        let width = ROWNUM_WIDTH + ACTION_WIDTH;
        this.columns.forEach((_col, c) => (width += this.colWidth(c)));
        return `width: ${width}px;`;
    }
    colStyle(c) {
        return `width: ${this.colWidth(c)}px;`;
    }
    stickyStyle(c) {
        if (c >= FROZEN) {
            return "";
        }
        let left = ROWNUM_WIDTH;
        for (let i = 0; i < c; i++) {
            left += this.colWidth(i);
        }
        return `left: ${left}px;`;
    }
    groupStyle(span) {
        return span.start < FROZEN ? this.stickyStyle(span.start) : "";
    }

    get range() {
        const a = this.state.active;
        const f = this.state.focus;
        return { r1: Math.min(a.r, f.r), r2: Math.max(a.r, f.r), c1: Math.min(a.c, f.c), c2: Math.max(a.c, f.c) };
    }
    inRange(r, c) {
        const g = this.range;
        return r >= g.r1 && r <= g.r2 && c >= g.c1 && c <= g.c2;
    }

    isEditable(r, c) {
        const row = this.rows[r];
        const col = this.columns[c];
        return Boolean(row && col && col.editable && this.batch.editable && !row.readonly.includes(col.key));
    }
    isEditing(r, c) {
        const ed = this.state.editing;
        return Boolean(ed && !ed.inFormula && ed.r === r && ed.c === c);
    }

    cellClass(r, c) {
        const row = this.rows[r];
        const col = this.columns[c];
        const cls = ["o_pcs_cell", NUMERIC.has(col.kind) ? "o_pcs_num" : "o_pcs_text"];
        if (c < FROZEN) {
            cls.push("o_pcs_frozen");
            if (c === FROZEN - 1) {
                cls.push("o_pcs_freeze_edge");
            }
        }
        if (!this.isEditable(r, c)) {
            cls.push("o_pcs_ro");
        }
        const ed = this.state.edits[row.id];
        if (ed && (col.key in ed || this.isPreview(row, col.key, ed))) {
            cls.push("o_pcs_dirty");
        }
        if (NUMERIC.has(col.kind) && Number(this.cellValue(row, col.key)) < 0) {
            cls.push("o_pcs_neg");
        }
        if (col.key === "payslip_check" && !ed && !row.check_ok) {
            cls.push("o_pcs_neg");
        }
        if (col.key === "net" || col.key === "gross" || col.key === "total_deductions") {
            cls.push("o_pcs_bold");
        }
        if (this.inRange(r, c)) {
            cls.push("o_pcs_inrange");
        }
        if (this.state.active.r === r && this.state.active.c === c) {
            cls.push("o_pcs_active");
        }
        if (this.state.focus.r === r && this.state.focus.c === c) {
            cls.push("o_pcs_focus");
        }
        if (this.isEditing(r, c)) {
            cls.push("o_pcs_editing");
        }
        return cls.join(" ");
    }

    letterClass(c) {
        const g = this.range;
        const cls = ["o_pcs_letter"];
        if (c < FROZEN) {
            cls.push("o_pcs_frozen");
        }
        if (c >= g.c1 && c <= g.c2 && this.rows.length) {
            cls.push("o_pcs_hl");
        }
        return cls.join(" ");
    }
    labelClass(c) {
        const cls = ["o_pcs_label", `o_pcs_grp_${this.groupKey(this.columns[c].group)}`];
        if (c < FROZEN) {
            cls.push("o_pcs_frozen");
            if (c === FROZEN - 1) {
                cls.push("o_pcs_freeze_edge");
            }
        }
        if (NUMERIC.has(this.columns[c].kind)) {
            cls.push("o_pcs_num");
        }
        return cls.join(" ");
    }
    groupClass(span) {
        const cls = ["o_pcs_group", `o_pcs_grp_${this.groupKey(span.label)}`];
        if (span.start < FROZEN) {
            cls.push("o_pcs_frozen");
        }
        return cls.join(" ");
    }
    groupKey(label) {
        return (label || "").toLowerCase().replace(/[^a-z]+/g, "_");
    }
    rowHeadClass(r, row) {
        const g = this.range;
        const cls = ["o_pcs_rownum"];
        if (r >= g.r1 && r <= g.r2) {
            cls.push("o_pcs_hl");
        }
        if (row.hold) {
            cls.push("o_pcs_hold");
        }
        return cls.join(" ");
    }
    rowTitle(row) {
        return row.hold ? _t("On hold: leave awaiting approval") : "";
    }
    savedTitle(row) {
        return sprintf(_t("Saved as draft %s by %s"), row.saved, row.saved_by);
    }
    saveButtonClass(row) {
        return this.isDirtyRow(row) ? "o_pcs_rowsave o_pcs_rowsave_dirty" : "o_pcs_rowsave";
    }

    totalText(col) {
        if (col.key === "employee_name") {
            return _t("Total");
        }
        if (col.kind !== "money") {
            return "";
        }
        let sum = 0;
        for (const row of this.rows) {
            sum += Number(this.cellValue(row, col.key)) || 0;
        }
        return MONEY.format(round2(sum));
    }
    totalClass(col, c) {
        const cls = ["o_pcs_total", col.kind === "money" ? "o_pcs_num" : "o_pcs_text"];
        if (c < FROZEN) {
            cls.push("o_pcs_frozen");
            if (c === FROZEN - 1) {
                cls.push("o_pcs_freeze_edge");
            }
        }
        return cls.join(" ");
    }

    get modeText() {
        if (this.state.status) {
            return this.state.status;
        }
        return this.state.editing ? _t("Edit") : _t("Ready");
    }
    get rangeStats() {
        const g = this.range;
        if (g.r1 === g.r2 && g.c1 === g.c2) {
            return "";
        }
        let count = 0;
        let sum = 0;
        for (let r = g.r1; r <= g.r2; r++) {
            for (let c = g.c1; c <= g.c2; c++) {
                const col = this.columns[c];
                if (col && NUMERIC.has(col.kind) && this.rows[r]) {
                    count += 1;
                    sum += Number(this.cellValue(this.rows[r], col.key)) || 0;
                }
            }
        }
        if (count < 2) {
            return "";
        }
        return sprintf(_t("Average: %s    Count: %s    Sum: %s"),
            MONEY.format(round2(sum / count)), count, MONEY.format(round2(sum)));
    }
    get countText() {
        const n = this.dirtyCount;
        const base = sprintf(_t("%s employees"), this.rows.length);
        return n ? `${base} · ${sprintf(_t("%s row(s) not saved"), n)}` : base;
    }

    // ------------------------------------------------------------------ editing
    parse(kind, text) {
        const t = `${text ?? ""}`.trim();
        if (kind === "bool") {
            if (/^(y|yes|true|1|x|\u2713)$/i.test(t)) {
                return { value: true };
            }
            if (/^(n|no|false|0|-)?$/i.test(t)) {
                return { value: false };
            }
            return { error: sprintf(_t('"%s": type Yes or No.'), t) };
        }
        if (kind === "hours" && /^\d+:\d{1,2}$/.test(t)) {
            const [h, m] = t.split(":").map(Number);
            return { value: round2(h + m / 60) };
        }
        if (NUMERIC.has(kind)) {
            if (!t) {
                return { value: 0 };
            }
            const n = Number(t.replace(/[,\s]/g, "").replace(/^\((.*)\)$/, "-$1"));
            if (!Number.isFinite(n)) {
                return { error: sprintf(_t('"%s" is not a number.'), t) };
            }
            return { value: kind === "int" ? Math.round(n) : round2(n) };
        }
        if (kind === "date") {
            if (!t) {
                return { value: "" };
            }
            let m = t.match(/^(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})$/);
            let y, mo, d;
            if (m) {
                [d, mo, y] = [Number(m[1]), Number(m[2]), Number(m[3])];
            } else if ((m = t.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/))) {
                [y, mo, d] = [Number(m[1]), Number(m[2]), Number(m[3])];
            } else {
                return { error: sprintf(_t('"%s" is not a date (DD/MM/YYYY).'), t) };
            }
            const dt = new Date(Date.UTC(y, mo - 1, d));
            if (dt.getUTCMonth() !== mo - 1 || dt.getUTCDate() !== d) {
                return { error: sprintf(_t('"%s" is not a date (DD/MM/YYYY).'), t) };
            }
            return { value: `${y}-${pad(mo)}-${pad(d)}` };
        }
        return { value: t };
    }

    /** Put a typed value in a cell (unsaved until Save as Draft); Paid Days sets Loss of Pay Days. */
    setCell(r, c, value, undoGroup) {
        const row = this.rows[r];
        let key = this.columns[c].key;
        if (key === "paid_days") {
            key = "lop_days";
            value = Math.max(round2(this.cellValue(row, "working_days") - value), 0);
        }
        const edits = this.state.edits;
        const current = edits[row.id] || {};
        undoGroup.push({ rowId: row.id, key, had: key in current, prev: current[key] });
        const next = { ...current };
        if (LOP_SOURCES.includes(key) && "lop_days" in current) {
            // attendance / leave typed after Loss of Pay Days: LOP follows them again (as on Save)
            undoGroup.push({ rowId: row.id, key: "lop_days", had: true, prev: current.lop_days });
            delete next.lop_days;
        }
        const saved = row.values[key];
        const same = typeof value === "number" ? round2(value) === round2(saved) : (value || "") === (saved || "");
        if (same) {
            delete next[key];
        } else {
            next[key] = value;
        }
        if (Object.keys(next).length) {
            edits[row.id] = next;
        } else {
            delete edits[row.id];
        }
    }

    pushUndo(group) {
        if (group.length) {
            this.undoStack.push(group);
            if (this.undoStack.length > 200) {
                this.undoStack.shift();
            }
        }
    }

    undo() {
        const group = this.undoStack.pop();
        if (!group) {
            return;
        }
        const edits = this.state.edits;
        for (const step of [...group].reverse()) {
            const next = { ...(edits[step.rowId] || {}) };
            if (step.had) {
                next[step.key] = step.prev;
            } else {
                delete next[step.key];
            }
            if (Object.keys(next).length) {
                edits[step.rowId] = next;
            } else {
                delete edits[step.rowId];
            }
        }
    }

    warnReadonly() {
        const col = this.columns[this.state.active.c];
        const row = this.rows[this.state.active.r];
        if (!this.batch.editable) {
            this.notification.add(_t("This payroll can no longer be changed."), { type: "warning" });
        } else if (col && row && col.group === "Leave Balance" && !row.leave_balance) {
            this.notification.add(_t("In Probation: no leave balance is printed on this payslip."), { type: "warning" });
        } else if (col && row && row.readonly.includes(col.key)) {
            this.notification.add(_t("EPF, ESI and Work From Home apply to India employees only."), { type: "warning" });
        } else if (col && !col.editable && ["Attendance", "Leave"].includes(col.group)) {
            this.notification.add(_t("This value is read from Attendance / Leave and cannot be typed."), { type: "warning" });
        } else {
            this.notification.add(_t("This cell is calculated from the others and cannot be typed."), { type: "warning" });
        }
    }

    startEdit(mode, initial = null, inFormula = false) {
        const { r, c } = this.state.active;
        if (!this.rows.length || this.state.busy) {
            return;
        }
        if (!this.isEditable(r, c)) {
            this.warnReadonly();
            return;
        }
        this.state.focus = { r, c };
        this.state.editing = { r, c, mode, inFormula, value: initial === null ? this.rawText(r, c) : initial };
    }

    /** Commit the cell being edited. False (editor stays open) when the value cannot be read. */
    commit() {
        const ed = this.state.editing;
        if (!ed) {
            return true;
        }
        const col = this.columns[ed.c];
        const res = this.parse(col.kind, ed.value);
        if (res.error) {
            this.notification.add(res.error, { type: "danger" });
            return false;
        }
        const group = [];
        if (ed.value !== this.rawText(ed.r, ed.c)) {
            this.setCell(ed.r, ed.c, res.value, group);
        }
        this.pushUndo(group);
        this.state.editing = null;
        return true;
    }

    cancelEdit() {
        this.state.editing = null;
        this.focusGrid();
    }

    onEditorInput(ev) {
        if (this.state.editing) {
            this.state.editing.value = ev.target.value;
        }
    }

    onEditorKeydown(ev) {
        const k = ev.key;
        ev.stopPropagation();
        const ed = this.state.editing;
        if (!ed) {
            return;
        }
        if (k === "Enter") {
            ev.preventDefault();
            if (this.commit()) {
                this.move(ev.shiftKey ? -1 : 1, 0);
            }
        } else if (k === "Tab") {
            ev.preventDefault();
            if (this.commit()) {
                this.move(0, ev.shiftKey ? -1 : 1);
            }
        } else if (k === "Escape") {
            ev.preventDefault();
            this.cancelEdit();
        } else if (k.startsWith("Arrow") && ed.mode === "enter" && !ed.inFormula) {
            ev.preventDefault();
            if (this.commit()) {
                this.arrow(k, false, false);
            }
        }
    }

    onEditorBlur() {
        const ed = this.state.editing;
        if (ed && !ed.inFormula) {
            if (!this.commit()) {
                this.state.editing = null;
            }
        }
    }

    // formula bar: shows the active cell, typing there edits it
    get formulaText() {
        const ed = this.state.editing;
        if (ed) {
            return ed.value;
        }
        return this.rawText(this.state.active.r, this.state.active.c);
    }
    get formulaReadonly() {
        return !this.isEditable(this.state.active.r, this.state.active.c);
    }
    onFormulaFocus() {
        if (!this.state.editing && !this.formulaReadonly) {
            this.startEdit("edit", null, true);
        }
    }
    onFormulaKeydown(ev) {
        ev.stopPropagation();
        if (ev.key === "Enter") {
            ev.preventDefault();
            if (this.commit()) {
                this.move(1, 0);
            }
        } else if (ev.key === "Escape") {
            ev.preventDefault();
            this.cancelEdit();
        } else if (ev.key === "Tab") {
            ev.preventDefault();
            if (this.commit()) {
                this.move(0, ev.shiftKey ? -1 : 1);
            }
        }
    }
    onFormulaBlur() {
        const ed = this.state.editing;
        if (ed && ed.inFormula && !this.commit()) {
            this.state.editing = null;
        }
    }

    // ------------------------------------------------------------------ selection & keyboard
    focusGrid() {
        if (this.gridRef.el && document.activeElement !== this.gridRef.el) {
            this.gridRef.el.focus({ preventScroll: true });
        }
    }

    moveTo(r, c, extend = false) {
        const lastR = Math.max(this.rows.length - 1, 0);
        const lastC = Math.max(this.columns.length - 1, 0);
        const pos = { r: Math.min(Math.max(r, 0), lastR), c: Math.min(Math.max(c, 0), lastC) };
        this.state.focus = pos;
        if (!extend) {
            this.state.active = { ...pos };
        }
        this.scrollPending = true;
        this.focusGrid();
    }

    move(dr, dc, extend = false) {
        const from = extend ? this.state.focus : this.state.active;
        this.moveTo(from.r + dr, from.c + dc, extend);
    }

    arrow(key, extend, jump) {
        const from = extend ? this.state.focus : this.state.active;
        const lastR = this.rows.length - 1;
        const lastC = this.columns.length - 1;
        const target = {
            ArrowUp: [jump ? 0 : from.r - 1, from.c],
            ArrowDown: [jump ? lastR : from.r + 1, from.c],
            ArrowLeft: [from.r, jump ? 0 : from.c - 1],
            ArrowRight: [from.r, jump ? lastC : from.c + 1],
        }[key];
        if (target) {
            this.moveTo(target[0], target[1], extend);
        }
    }

    selectAll() {
        this.state.active = { r: 0, c: 0 };
        this.state.focus = { r: Math.max(this.rows.length - 1, 0), c: Math.max(this.columns.length - 1, 0) };
    }

    onCornerMouseDown(ev) {
        ev.preventDefault();
        if (this.state.editing && !this.commit()) {
            return;
        }
        this.selectAll();
        this.focusGrid();
    }

    selectColumn(ev, c) {
        if (this.state.editing && !this.commit()) {
            return;
        }
        ev.preventDefault();
        this.state.active = { r: 0, c };
        this.state.focus = { r: Math.max(this.rows.length - 1, 0), c };
        this.focusGrid();
    }

    selectRow(ev, r) {
        if (this.state.editing && !this.commit()) {
            return;
        }
        ev.preventDefault();
        this.state.active = { r, c: 0 };
        this.state.focus = { r, c: Math.max(this.columns.length - 1, 0) };
        this.focusGrid();
    }

    onCellMouseDown(ev, r, c) {
        if (ev.button !== 0 || ev.target.classList.contains("o_pcs_editor")) {
            return;
        }
        if (this.state.editing && !this.commit()) {
            ev.preventDefault();
            return;
        }
        ev.preventDefault();
        if (ev.shiftKey) {
            this.state.focus = { r, c };
        } else {
            this.state.active = { r, c };
            this.state.focus = { r, c };
        }
        this.dragging = true;
        this.focusGrid();
    }

    onCellMouseEnter(r, c) {
        if (this.dragging) {
            this.state.focus = { r, c };
        }
    }

    onCellDblClick(r, c) {
        this.state.active = { r, c };
        this.state.focus = { r, c };
        this.startEdit("edit");
    }

    onGridKeydown(ev) {
        if (!this.state.data || this.state.busy || this.state.editing) {
            return;
        }
        const k = ev.key;
        const ctrl = ev.ctrlKey || ev.metaKey;
        const lower = k.length === 1 ? k.toLowerCase() : k;
        let handled = true;
        if (ctrl && lower === "z") {
            this.undo();
        } else if (ctrl && lower === "s") {
            this.saveAll();
        } else if (ctrl && lower === "a") {
            this.selectAll();
        } else if (ctrl && lower === "d") {
            this.fillDown();
        } else if (ctrl && ["c", "v", "x"].includes(lower)) {
            handled = false;                  // the copy / paste events do it
        } else if (k.startsWith("Arrow")) {
            this.arrow(k, ev.shiftKey, ctrl);
        } else if (k === "Tab") {
            this.move(0, ev.shiftKey ? -1 : 1);
        } else if (k === "Enter") {
            this.move(ev.shiftKey ? -1 : 1, 0);
        } else if (k === "F2") {
            this.startEdit("edit");
        } else if (k === "Delete") {
            this.clearRange();
        } else if (k === "Backspace") {
            this.startEdit("enter", "");
        } else if (k === "Home") {
            this.moveTo(ctrl ? 0 : this.state.focus.r, 0, ev.shiftKey);
        } else if (k === "End") {
            this.moveTo(ctrl ? this.rows.length - 1 : this.state.focus.r, this.columns.length - 1, ev.shiftKey);
        } else if (k === "PageDown") {
            this.move(PAGE, 0, ev.shiftKey);
        } else if (k === "PageUp") {
            this.move(-PAGE, 0, ev.shiftKey);
        } else if (k === "Escape") {
            this.state.focus = { ...this.state.active };   // never closes the sheet: use Close
        } else if (k.length === 1 && !ctrl && !ev.altKey) {
            this.startEdit("enter", k);
        } else {
            handled = false;
        }
        if (handled) {
            ev.preventDefault();
            ev.stopPropagation();
        }
    }

    clearRange() {
        const g = this.range;
        const group = [];
        let skipped = 0;
        for (let r = g.r1; r <= g.r2; r++) {
            for (let c = g.c1; c <= g.c2; c++) {
                if (!this.isEditable(r, c)) {
                    skipped++;
                    continue;
                }
                const kind = this.columns[c].kind;
                this.setCell(r, c, NUMERIC.has(kind) ? 0 : kind === "bool" ? false : "", group);
            }
        }
        this.pushUndo(group);
        if (!group.length && skipped) {
            this.warnReadonly();
        }
    }

    fillDown() {
        const g = this.range;
        if (g.r2 === g.r1) {
            return;
        }
        const group = [];
        for (let c = g.c1; c <= g.c2; c++) {
            const col = this.columns[c];
            const top = this.cellValue(this.rows[g.r1], col.key);
            for (let r = g.r1 + 1; r <= g.r2; r++) {
                if (this.isEditable(r, c)) {
                    this.setCell(r, c, top, group);
                }
            }
        }
        this.pushUndo(group);
    }

    // ------------------------------------------------------------------ clipboard (Excel compatible)
    gridHasFocus() {
        return this.gridRef.el && document.activeElement === this.gridRef.el && !this.state.editing;
    }

    onCopy(ev) {
        if (!this.gridHasFocus()) {
            return;
        }
        const g = this.range;
        const lines = [];
        for (let r = g.r1; r <= g.r2; r++) {
            const cells = [];
            for (let c = g.c1; c <= g.c2; c++) {
                cells.push(this.rawText(r, c));
            }
            lines.push(cells.join("\t"));
        }
        ev.clipboardData.setData("text/plain", lines.join("\r\n"));
        ev.preventDefault();
        this.state.status = _t("Copied");
        setTimeout(() => (this.state.status = ""), 1200);
    }

    onPaste(ev) {
        if (!this.gridHasFocus() || this.state.busy) {
            return;
        }
        ev.preventDefault();
        const text = (ev.clipboardData && ev.clipboardData.getData("text/plain")) || "";
        const lines = text.replace(/\r\n?/g, "\n").split("\n");
        if (lines.length > 1 && lines[lines.length - 1] === "") {
            lines.pop();
        }
        const matrix = lines.map((line) => line.split("\t"));
        if (!matrix.length) {
            return;
        }
        const g = this.range;
        const group = [];
        let skipped = 0;
        let bad = 0;
        const put = (r, c, txt) => {
            if (r >= this.rows.length || c >= this.columns.length) {
                return;
            }
            if (!this.isEditable(r, c)) {
                skipped++;
                return;
            }
            const res = this.parse(this.columns[c].kind, txt);
            if (res.error) {
                bad++;
                return;
            }
            this.setCell(r, c, res.value, group);
        };
        if (matrix.length === 1 && matrix[0].length === 1 && (g.r2 > g.r1 || g.c2 > g.c1)) {
            // one value into a selected range: every cell of it (as Excel does)
            for (let r = g.r1; r <= g.r2; r++) {
                for (let c = g.c1; c <= g.c2; c++) {
                    put(r, c, matrix[0][0]);
                }
            }
        } else {
            matrix.forEach((cells, i) => cells.forEach((txt, j) => put(g.r1 + i, g.c1 + j, txt)));
            this.state.focus = {
                r: Math.min(g.r1 + matrix.length - 1, this.rows.length - 1),
                c: Math.min(g.c1 + Math.max(...matrix.map((m) => m.length)) - 1, this.columns.length - 1),
            };
        }
        this.pushUndo(group);
        if (skipped || bad) {
            const parts = [];
            if (skipped) {
                parts.push(sprintf(_t("%s calculated / locked cell(s) left as they are"), skipped));
            }
            if (bad) {
                parts.push(sprintf(_t("%s value(s) that are not numbers / dates skipped"), bad));
            }
            this.notification.add(parts.join("; "), { type: "warning" });
        }
    }

    // ------------------------------------------------------------------ save / submit / close
    async saveRows(rowIds) {
        if (this.state.busy || (this.state.editing && !this.commit())) {
            return;
        }
        const changes = {};
        for (const id of rowIds) {
            if (this.state.edits[id]) {
                changes[id] = this.state.edits[id];
            }
        }
        this.state.busy = true;
        this.state.status = _t("Saving...");
        try {
            const data = await this.orm.call("payroll.country.batch", "sheet_save", [[this.batchId], changes, rowIds]);
            for (const id of rowIds) {
                delete this.state.edits[id];
            }
            this.undoStack = this.undoStack
                .map((group) => group.filter((step) => !rowIds.includes(step.rowId)))
                .filter((group) => group.length);
            this.setData(data);
            const names = this.rows.filter((row) => rowIds.includes(row.id)).map((row) => row.values.employee_name);
            this.notification.add(
                rowIds.length === 1
                    ? sprintf(_t("%s saved as draft and recalculated."), names[0] || "")
                    : sprintf(_t("%s employee row(s) saved as draft and recalculated."), rowIds.length),
                { type: "success" }
            );
        } finally {
            this.state.busy = false;
            this.state.status = "";
            this.focusGrid();
        }
    }

    saveRow(row) {
        return this.saveRows([row.id]);
    }

    saveAll() {
        if (this.state.editing && !this.commit()) {
            return;
        }
        const ids = Object.keys(this.state.edits).map(Number);
        if (!ids.length) {
            this.notification.add(_t("Nothing to save: no cell has been changed."), { type: "info" });
            return;
        }
        return this.saveRows(ids);
    }

    onSubmit() {
        if (this.state.busy || (this.state.editing && !this.commit())) {
            return;
        }
        const n = this.dirtyCount;
        this.dialog.add(ConfirmationDialog, {
            title: _t("Submit for Approval"),
            body: n
                ? sprintf(_t("%s employee row(s) have unsaved changes: they are saved first. Then this payroll goes to the Payroll Admins for approval and its values are locked."), n)
                : _t("Submit this payroll to the Payroll Admins for approval? Its values are locked after submission."),
            confirmLabel: _t("Submit"),
            confirm: () => this.submit(),
            cancel: () => {},
        });
    }

    async submit() {
        this.state.busy = true;
        this.state.status = _t("Submitting...");
        try {
            const res = await this.orm.call("payroll.country.batch", "sheet_submit", [[this.batchId], this.state.edits]);
            this.state.edits = {};
            this.undoStack = [];
            if (res.submitted) {
                this.notification.add(res.message, { title: res.title, type: "success" });
                await this.actionService.doAction({ type: "ir.actions.act_window_close" });
                return;
            }
            // the typed cells are saved; why it cannot be submitted yet
            this.setData(await this.orm.call("payroll.country.batch", "sheet_data", [[this.batchId]]));
            this.notification.add(res.message, { title: res.title, type: "danger", sticky: true });
        } finally {
            this.state.busy = false;
            this.state.status = "";
        }
    }

    onClose() {
        if (this.state.editing) {
            this.commit();
        }
        const close = () => this.actionService.doAction({ type: "ir.actions.act_window_close" });
        if (!this.dirtyCount) {
            return close();
        }
        this.dialog.add(ConfirmationDialog, {
            title: _t("Unsaved changes"),
            body: sprintf(_t("%s employee row(s) have changes that are not saved. Close and lose them?"), this.dirtyCount),
            confirmLabel: _t("Close without saving"),
            confirm: close,
            cancel: () => {},
        });
    }
}

registry.category("actions").add("payroll_country_sheet", PayrollSheet);

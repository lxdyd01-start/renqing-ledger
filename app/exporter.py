"""Excel 导出：按筛选条件把数据库内容导出为多工作表 .xlsx。"""
from __future__ import annotations

from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

from .db import get_conn

HEAD_FILL = PatternFill("solid", fgColor="B3382C")
HEAD_FONT = Font(color="FFFFFF", bold=True, size=11)
CENTER = Alignment(horizontal="center", vertical="center")
THIN = Side(style="thin", color="E6E2DB")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def _write_sheet(ws, headers: list[str], rows: list[list], widths: list[int],
                 money_cols: set[int] | None = None):
    money_cols = money_cols or set()
    ws.append(headers)
    for c in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=c)
        cell.fill = HEAD_FILL
        cell.font = HEAD_FONT
        cell.alignment = CENTER
        cell.border = BORDER
    for r in rows:
        ws.append(r)
    for idx, w in enumerate(widths, start=1):
        ws.column_dimensions[ws.cell(row=1, column=idx).column_letter].width = w
    for col in money_cols:
        for row in range(2, ws.max_row + 1):
            cell = ws.cell(row=row, column=col)
            cell.number_format = '#,##0'
            cell.alignment = Alignment(horizontal="right", vertical="center")
    ws.freeze_panes = "A2"


def _filtered_rows(conn, f: dict):
    """按筛选条件查询礼金记录（含事件与户信息）。"""
    where = ["1=1"]
    params: list = []

    name = (f.get("name") or "").strip()
    if name:
        where.append("h.name LIKE ?")
        params.append(f"%{name}%")

    event = (f.get("event") or "").strip()
    if event:
        where.append("e.title LIKE ?")
        params.append(f"%{event}%")

    direction = (f.get("direction") or "").strip()
    if direction in ("in", "out"):
        where.append("g.direction = ?")
        params.append(direction)

    date_from = (f.get("date_from") or "").strip()
    if date_from:
        where.append("g.gift_date >= ?")
        params.append(date_from)

    date_to = (f.get("date_to") or "").strip()
    if date_to:
        where.append("g.gift_date <= ?")
        params.append(date_to)

    event_type = (f.get("event_type") or "").strip()
    if event_type and event_type != "全部":
        where.append("e.event_type = ?")
        params.append(event_type)

    own = (f.get("own") or "").strip()
    if own == "own":
        where.append("e.is_own = 1")
    elif own == "others":
        where.append("e.is_own = 0")

    amt_min = (f.get("amount_min") or "").strip()
    if amt_min:
        try:
            params.append(int(amt_min))
            where.append("(g.amount+g.tea_amount) >= ?")
        except ValueError:
            pass

    amt_max = (f.get("amount_max") or "").strip()
    if amt_max:
        try:
            params.append(int(amt_max))
            where.append("(g.amount+g.tea_amount) <= ?")
        except ValueError:
            pass

    source = (f.get("source") or "").strip()
    if source == "xls":
        where.append("g.source LIKE 'xls:%'")
    elif source == "manual":
        where.append("g.source NOT LIKE 'xls:%'")

    sql = (
        "SELECT g.id, g.gift_date, g.direction, g.amount, g.tea_amount, g.note, g.source, "
        "g.household_id AS hid, g.event_id AS eid, "
        "e.title AS event_title, e.event_type, e.is_own, e.event_date, e.note AS event_note, "
        "h.name AS pname "
        "FROM gifts g LEFT JOIN events e ON e.id=g.event_id "
        "LEFT JOIN households h ON h.id=g.household_id "
        "WHERE " + " AND ".join(where) + " ORDER BY g.gift_date DESC, g.id DESC"
    )
    return conn.execute(sql, params).fetchall()


def export_stat(filters: dict | None = None) -> dict:
    """按筛选条件返回匹配统计，不生成文件。"""
    conn = get_conn()
    rows = _filtered_rows(conn, filters or {})
    hid_set = {r["hid"] for r in rows if r["hid"]}
    eid_set = {r["eid"] for r in rows if r["eid"]}
    conn.close()
    return {
        "rows": len(rows),
        "households": len(hid_set),
        "events": len(eid_set),
        "out": sum(r["amount"] + r["tea_amount"] for r in rows if r["direction"] == "out"),
        "in": sum(r["amount"] + r["tea_amount"] for r in rows if r["direction"] == "in"),
    }


def build_workbook(filters: dict | None = None) -> tuple[BytesIO, dict]:
    """生成工作簿，返回 (字节流, 统计信息)。filters 为空则导出全部。"""
    f = filters or {}
    conn = get_conn()
    rows = _filtered_rows(conn, f)
    wb = Workbook()

    # ---------- 1. 礼金明细 ----------
    ws = wb.active
    ws.title = "礼金明细"
    detail = []
    for r in rows:
        detail.append([
            r["gift_date"] or "", r["event_type"] or "", r["event_title"] or "",
            r["pname"] or "", "送出" if r["direction"] == "out" else "收到",
            r["amount"], r["tea_amount"], r["amount"] + r["tea_amount"],
            r["note"] or "", "历史Excel" if (r["source"] or "").startswith("xls:") else "日常记账",
            "" if r["eid"] is None else ("我家办事" if r["is_own"] else "别人家"),
            r["event_date"] or "", r["event_note"] or "",
        ])
    _write_sheet(ws,
                 ["日期", "类型", "事件", "对方", "方向", "礼金", "茶钱", "合计", "备注", "来源",
                  "归属", "事件日期", "事件备注"],
                 detail, [13, 9, 24, 14, 7, 10, 9, 10, 20, 11, 11, 13, 24], money_cols={6, 7, 8})

    # 基于筛选结果聚合下面三表，保证四表数据一致
    hid_set = {r["hid"] for r in rows if r["hid"]}
    eid_set = {r["eid"] for r in rows if r["eid"]}

    # ---------- 2. 亲友名录 ----------
    ws2 = wb.create_sheet("亲友名录")
    by_h: dict[int, dict] = {}
    for r in rows:
        hid = r["hid"]
        if not hid:
            continue
        d = by_h.setdefault(hid, {"name": r["pname"], "cnt": 0, "out": 0, "in": 0, "last": ""})
        total = r["amount"] + r["tea_amount"]
        d["cnt"] += 1
        if r["direction"] == "out":
            d["out"] += total
        else:
            d["in"] += total
        if r["gift_date"] and r["gift_date"] > d["last"]:
            d["last"] = r["gift_date"]
    members = []
    for hid in sorted(by_h, key=lambda x: by_h[x]["name"] or ""):
        d = by_h[hid]
        members.append([d["name"], d["cnt"], d["out"], d["in"],
                        d["out"] - d["in"], d["last"], ""])
    _write_sheet(ws2,
                 ["户名", "往来笔数", "我送出", "对方送来", "净额(送出-收到)", "最近往来日期", "备注"],
                 members, [16, 11, 12, 12, 16, 15, 24], money_cols={3, 4, 5})

    # ---------- 3. 事件列表 ----------
    ws3 = wb.create_sheet("事件列表")
    by_e: dict[int, dict] = {}
    for r in rows:
        eid = r["eid"]
        if not eid:
            continue
        d = by_e.setdefault(eid, {"title": r["event_title"], "type": r["event_type"] or "",
                                  "date": r["event_date"] or "", "own": r["is_own"],
                                  "cnt": 0, "amt": 0, "note": r["event_note"] or ""})
        d["cnt"] += 1
        d["amt"] += r["amount"] + r["tea_amount"]
    events = []
    for eid in sorted(by_e, key=lambda x: (by_e[x]["date"] or ""), reverse=True):
        d = by_e[eid]
        events.append([d["title"], d["type"], d["date"],
                       "我家办事" if d["own"] else "别人家", d["cnt"], d["amt"], d["note"]])
    _write_sheet(ws3,
                 ["办事名称", "类型", "日期", "归属", "笔数", "金额合计", "备注"],
                 events, [26, 9, 13, 10, 9, 12, 22], money_cols={6})

    # ---------- 4. 往来汇总 ----------
    ws4 = wb.create_sheet("往来汇总")
    summary = []
    for hid in sorted(by_h, key=lambda x: -(by_h[x]["out"] - by_h[x]["in"])):
        d = by_h[hid]
        net = d["out"] - d["in"]
        meaning = "我家累计多送" if net > 0 else ("亲友累计多送我家" if net < 0 else "基本持平")
        summary.append([d["name"], d["out"], d["in"], net, meaning])
    _write_sheet(ws4,
                 ["对方", "我送出合计", "对方送来合计", "净额(送出-收到)", "说明"],
                 summary, [16, 14, 15, 17, 14], money_cols={2, 3, 4})

    conn.close()
    bio = BytesIO()
    wb.save(bio)
    bio.seek(0)
    stat = {
        "rows": len(rows),
        "households": len(hid_set),
        "events": len(eid_set),
        "out": sum(r["amount"] + r["tea_amount"] for r in rows if r["direction"] == "out"),
        "in": sum(r["amount"] + r["tea_amount"] for r in rows if r["direction"] == "in"),
    }
    return bio, stat

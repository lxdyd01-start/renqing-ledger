"""入库逻辑：把解析后的礼金记录写入数据库，支持相似名合并决定，入库前自动备份。"""
from __future__ import annotations

from collections import Counter
from datetime import datetime

from .db import get_conn, transaction, now_str, backup_db
from .importer import ParsedGift
from .naming import event_occasion, outgoing_event_title


def _resolve_name(name: str, merge_map: dict[str, str]) -> str:
    """按审核决定把别名归并到标准姓名，支持多级归并。"""
    seen = set()
    cur = name
    while cur in merge_map and cur not in seen:
        seen.add(cur)
        cur = merge_map[cur]
    return cur


def existing_gift_count() -> int:
    """库中现有礼金笔数（用于导入时提示会追加到现有数据后面）。"""
    with get_conn() as conn:
        return conn.execute("SELECT COUNT(*) AS n FROM gifts").fetchone()["n"]


def _gift_identity(name: str, direction: str, amount: int, tea: int,
                   gift_date: str | None, event_title: str | None, note: str | None) -> tuple:
    occasion = event_occasion(event_title) if direction == "out" else str(event_title or "").strip()
    return (
        name, direction, int(amount), int(tea), gift_date or "", occasion, note or "",
    )


def _existing_identities(conn) -> Counter:
    rows = conn.execute(
        "SELECT h.name,g.direction,g.amount,g.tea_amount,g.gift_date,g.note,e.title AS event_title "
        "FROM gifts g JOIN households h ON h.id=g.household_id "
        "LEFT JOIN events e ON e.id=g.event_id"
    ).fetchall()
    return Counter(
        _gift_identity(r["name"], r["direction"], r["amount"], r["tea_amount"],
                       r["gift_date"], r["event_title"], r["note"])
        for r in rows
    )


def analyze_import_duplicates(gifts: list[ParsedGift],
                              merge_map: dict[str, str] | None = None) -> dict:
    """比较待导入记录与现有账本，返回可跳过的完全相同记录数。"""
    merge_map = merge_map or {}
    with get_conn() as conn:
        existing = _existing_identities(conn)
    matching = 0
    for g in gifts:
        name = _resolve_name(g.name, merge_map)
        title = outgoing_event_title(name, g.event_title) if g.direction == "out" else g.event_title
        identity = _gift_identity(name, g.direction, g.amount, g.tea, g.gift_date, title, g.note)
        if existing[identity] > 0:
            existing[identity] -= 1
            matching += 1
    return {"matching_rows": matching, "existing_rows": sum(existing.values()) + matching}


def commit_import(gifts: list[ParsedGift], merge_map: dict[str, str] | None,
                  recorded_by: int | None, do_backup: bool = True,
                  skip_duplicates: bool = True) -> dict:
    """把解析记录写入数据库。返回统计信息。"""
    merge_map = merge_map or {}
    backup_path = backup_db() if do_backup else None
    ts = now_str()

    household_ids: dict[str, int] = {}
    event_ids: dict[tuple, int] = {}
    created_households = 0
    created_events = 0
    inserted = 0
    skipped_duplicates = 0

    with transaction() as conn:
        # 载入已有户
        for row in conn.execute("SELECT id,name FROM households"):
            household_ids[row["name"]] = row["id"]
        existing_identities = _existing_identities(conn)

        for g in gifts:
            name = _resolve_name(g.name, merge_map)
            if not name:
                continue
            if g.direction == "out":
                title = outgoing_event_title(name, g.event_title)
                occasion = event_occasion(g.event_title)
                ekey = ("out", name, occasion, g.gift_date or "")
                etype = g.event_type or _guess_event_type(occasion)
            else:
                title = g.event_title or "收礼"
                ekey = ("in", title, g.gift_date or "")
                etype = g.event_type or "其他"

            identity = _gift_identity(name, g.direction, g.amount, g.tea, g.gift_date, title, g.note)
            if skip_duplicates and existing_identities[identity] > 0:
                existing_identities[identity] -= 1
                skipped_duplicates += 1
                continue

            # 户：同名归同一户
            if name not in household_ids:
                cur = conn.execute(
                    "INSERT INTO households (name,note,created_at) VALUES (?,?,?)",
                    (name, f"从历史Excel导入（原名：{g.name}）" if g.name != name else "从历史Excel导入", ts),
                )
                household_ids[name] = cur.lastrowid
                created_households += 1
            hid = household_ids[name]

            # 事件：吃酒表按"姓名+事由+日期"建事件；收到表按事件标题+日期建事件
            if ekey not in event_ids:
                event_source = "xls:" + "|".join(str(x) for x in ekey)
                row = conn.execute(
                    "SELECT id FROM events WHERE source=? ORDER BY id LIMIT 1",
                    (event_source,),
                ).fetchone()
                if row:
                    event_ids[ekey] = row["id"]
                    if g.event_is_own is not None:
                        conn.execute("UPDATE events SET is_own=? WHERE id=?", (int(g.event_is_own), row["id"]))
                    if g.event_note:
                        conn.execute("UPDATE events SET note=? WHERE id=?", (g.event_note, row["id"]))
                else:
                    is_own = int(g.event_is_own) if g.event_is_own is not None else 0
                    cur = conn.execute(
                        "INSERT INTO events (title,event_type,event_date,host_household_id,is_own,source,note,created_at) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        (title, etype, g.gift_date, hid if g.direction == "in" else None,
                         is_own, event_source, g.event_note or f"历史导入·{g.sheet}", ts),
                    )
                    event_ids[ekey] = cur.lastrowid
                    created_events += 1
            eid = event_ids[ekey]

            # 每条礼金记录独立入库，不合并
            gift_source = g.source or f"xls:{g.sheet}#{g.excel_row}"
            conn.execute(
                "INSERT INTO gifts (event_id,household_id,direction,amount,tea_amount,gift_date,note,recorded_by,source,created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (eid, hid, g.direction, g.amount, g.tea, g.gift_date,
                 g.note or None, recorded_by, gift_source, ts),
            )
            inserted += 1

    return {
        "backup": backup_path,
        "households": created_households,
        "events": created_events,
        "gifts": inserted,
        "skipped_duplicates": skipped_duplicates,
    }


def _guess_event_type(reason: str) -> str:
    """根据事由文本推断事件类型，用于统计分类。"""
    if not reason:
        return "其他"
    if any(k in reason for k in ("结婚", "出嫁", "接媳", "嫁女", "婚")):
        return "婚嫁"
    if any(k in reason for k in ("寿", "生日", "做寿")):
        return "寿宴"
    if any(k in reason for k in ("去世", "丧", "母故", "父故", "吊")):
        return "丧事"
    if any(k in reason for k in ("生", "满月", "宝宝", "二胎")):
        return "满月"
    if any(k in reason for k in ("学酒", "升学", "考上")):
        return "升学"
    if any(k in reason for k in ("乔迁", "搬家", "新居")):
        return "乔迁"
    return "其他"


def _validate_date(value: str | None, label: str = "日期") -> str | None:
    if not value:
        return None
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"{label}格式不正确") from exc
    return value


def recent_gifts(limit: int = 5) -> list[dict]:
    """首页最近记账，按录入时间和礼金 ID 倒序。"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT g.id,g.household_id AS hid,g.event_id,g.direction,g.amount,g.tea_amount,"
            "g.gift_date,g.note,e.title AS event_title,h.name FROM gifts g "
            "JOIN households h ON h.id=g.household_id LEFT JOIN events e ON e.id=g.event_id "
            "ORDER BY COALESCE(g.gift_date,'') DESC, g.id DESC LIMIT ?",
            (max(1, min(int(limit), 20)),),
        ).fetchall()
        return [{
            "id": r["id"], "hid": r["hid"], "event_id": r["event_id"], "name": r["name"],
            "direction": r["direction"], "total": r["amount"] + r["tea_amount"],
            "date": r["gift_date"], "note": r["note"], "event": r["event_title"],
        } for r in rows]


def outgoing_gifts() -> list[dict]:
    """日常随礼明细，按随礼日期从近到远排列。"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT g.id,g.household_id AS hid,g.event_id,g.amount+g.tea_amount AS total,"
            "g.gift_date AS date,g.note,e.title AS event,h.name FROM gifts g "
            "JOIN households h ON h.id=g.household_id LEFT JOIN events e ON e.id=g.event_id "
            "WHERE g.direction='out' "
            "ORDER BY COALESCE(g.gift_date,'') DESC, g.id DESC"
        ).fetchall()
        return [dict(r) for r in rows]


def stats_overview() -> dict:
    """首页概览统计。"""
    with get_conn() as conn:
        out_row = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(amount+tea_amount),0) AS amt FROM gifts WHERE direction='out'"
        ).fetchone()
        in_row = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(amount+tea_amount),0) AS amt FROM gifts WHERE direction='in'"
        ).fetchone()
        households = conn.execute("SELECT COUNT(*) AS n FROM households").fetchone()["n"]
        events = conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"]
        return {
            "out_count": out_row["n"], "out_amount": out_row["amt"],
            "in_count": in_row["n"], "in_amount": in_row["amt"],
            "households": households, "events": events,
            # 净额 = 送出 − 收到；正 = 对方欠我家人情，负 = 我家欠对方
            "net": out_row["amt"] - in_row["amt"],
        }


def person_summary() -> list[dict]:
    """按户汇总往来：每户送出、收到、净额。净额=送出-收到（正=对方欠我家人情）。"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT h.id AS hid, h.name AS name, "
            "COALESCE(SUM(CASE WHEN g.direction='out' THEN g.amount+g.tea_amount ELSE 0 END),0) AS out_amt, "
            "COALESCE(SUM(CASE WHEN g.direction='in' THEN g.amount+g.tea_amount ELSE 0 END),0) AS in_amt, "
            "COUNT(g.id) AS cnt "
            "FROM households h LEFT JOIN gifts g ON g.household_id=h.id "
            "GROUP BY h.id ORDER BY (out_amt - in_amt) DESC"
        ).fetchall()
        result = []
        for r in rows:
            result.append({
                "hid": r["hid"], "name": r["name"],
                "out_amt": r["out_amt"], "in_amt": r["in_amt"],
                "net": r["out_amt"] - r["in_amt"], "count": r["cnt"],
            })
        return result


def person_detail(hid: int) -> dict | None:
    """某户的完整往来明细。"""
    with get_conn() as conn:
        h = conn.execute("SELECT id,name FROM households WHERE id=?", (hid,)).fetchone()
        if not h:
            return None
        rows = conn.execute(
            "SELECT g.id, g.household_id AS hid, g.event_id, g.direction, g.amount, g.tea_amount, "
            "g.gift_date, g.note, e.title AS event_title, e.event_type "
            "FROM gifts g LEFT JOIN events e ON e.id=g.event_id "
            "WHERE g.household_id=? ORDER BY g.gift_date DESC, g.id DESC", (hid,)
        ).fetchall()
        gifts = []
        out_amt = in_amt = 0
        for r in rows:
            total = r["amount"] + r["tea_amount"]
            if r["direction"] == "out":
                out_amt += total
            else:
                in_amt += total
            gifts.append({
                "id": r["id"], "hid": r["hid"], "event_id": r["event_id"],
                "direction": r["direction"],
                "amount": r["amount"], "tea": r["tea_amount"], "total": total,
                "date": r["gift_date"], "note": r["note"],
                "event": r["event_title"], "event_type": r["event_type"],
            })
        return {
            "hid": hid, "name": h["name"], "gifts": gifts,
            "out_amt": out_amt, "in_amt": in_amt, "net": out_amt - in_amt,
            "count": len(gifts),
        }


def event_list() -> list[dict]:
    """事件列表：每个事件的金额、笔数及单笔最高、最低记录。"""
    with get_conn() as conn:
        rows = conn.execute(
            "WITH totals AS ("
            " SELECT event_id,COUNT(*) AS cnt,SUM(amount+tea_amount) AS amt "
            " FROM gifts WHERE event_id IS NOT NULL GROUP BY event_id"
            "), ranked AS ("
            " SELECT id,event_id,household_id,amount+tea_amount AS total,"
            " ROW_NUMBER() OVER (PARTITION BY event_id ORDER BY amount+tea_amount DESC,id) AS high_rank,"
            " ROW_NUMBER() OVER (PARTITION BY event_id ORDER BY amount+tea_amount,id) AS low_rank"
            " FROM gifts WHERE event_id IS NOT NULL"
            ") "
            "SELECT e.id,e.title,e.event_type,e.event_date,e.is_own,"
            "COALESCE(t.cnt,0) AS cnt,COALESCE(t.amt,0) AS amt,"
            "hi.household_id AS high_hid,hhi.name AS high_name,hi.total AS high_amount,"
            "lo.household_id AS low_hid,hlo.name AS low_name,lo.total AS low_amount "
            "FROM events e "
            "LEFT JOIN totals t ON t.event_id=e.id "
            "LEFT JOIN ranked hi ON hi.event_id=e.id AND hi.high_rank=1 "
            "LEFT JOIN households hhi ON hhi.id=hi.household_id "
            "LEFT JOIN ranked lo ON lo.event_id=e.id AND lo.low_rank=1 "
            "LEFT JOIN households hlo ON hlo.id=lo.household_id "
            "ORDER BY e.event_date DESC,e.id DESC"
        ).fetchall()
        return [dict(r) for r in rows]


def event_detail(eid: int) -> dict | None:
    """某事件的全部礼金明细。"""
    with get_conn() as conn:
        e = conn.execute("SELECT id,title,event_type,event_date,is_own,note FROM events WHERE id=?", (eid,)).fetchone()
        if not e:
            return None
        rows = conn.execute(
            "SELECT g.id, g.direction, g.amount, g.tea_amount, g.gift_date, g.note, "
            "h.name AS pname, h.id AS hid "
            "FROM gifts g LEFT JOIN households h ON h.id=g.household_id "
            "WHERE g.event_id=? ORDER BY (g.amount+g.tea_amount) DESC, g.id DESC", (eid,)
        ).fetchall()
        gifts = []
        for r in rows:
            gifts.append({
                "id": r["id"], "hid": r["hid"], "name": r["pname"],
                "direction": r["direction"],
                "amount": r["amount"], "tea": r["tea_amount"],
                "total": r["amount"] + r["tea_amount"],
                "date": r["gift_date"], "note": r["note"],
            })
        return {
            "eid": eid, "title": e["title"], "event_type": e["event_type"],
            "date": e["event_date"], "is_own": e["is_own"], "event_note": e["note"],
            "gifts": gifts, "count": len(gifts),
            "total": sum(x["total"] for x in gifts),
        }


def year_stats() -> list[dict]:
    """按年份统计送出/收到。"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT SUBSTR(gift_date,1,4) AS yr, "
            "SUM(CASE WHEN direction='out' THEN amount+tea_amount ELSE 0 END) AS out_amt, "
            "SUM(CASE WHEN direction='in' THEN amount+tea_amount ELSE 0 END) AS in_amt, "
            "COUNT(*) AS cnt "
            "FROM gifts WHERE gift_date IS NOT NULL AND gift_date != '' "
            "GROUP BY yr ORDER BY yr"
        ).fetchall()
        result = []
        for r in rows:
            result.append({
                "year": r["yr"], "out_amt": r["out_amt"] or 0,
                "in_amt": r["in_amt"] or 0, "count": r["cnt"],
            })
        return result


# ============ 功能④：日常随手记 ============

def search_households(keyword: str, limit: int = 12) -> list[dict]:
    """输入联想：按户名模糊匹配，返回最相关的若干户。"""
    kw = (keyword or "").strip()
    if not kw:
        return []
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT h.id, h.name, COUNT(g.id) AS cnt "
            "FROM households h LEFT JOIN gifts g ON g.household_id=h.id "
            "WHERE h.name LIKE ? GROUP BY h.id "
            "ORDER BY (CASE WHEN h.name=? THEN 0 WHEN h.name LIKE ? THEN 1 ELSE 2 END), cnt DESC, h.name "
            "LIMIT ?",
            (f"%{kw}%", kw, f"{kw}%", limit),
        ).fetchall()
        return [{"hid": r["id"], "name": r["name"], "count": r["cnt"]} for r in rows]


def ensure_household(name: str, note: str | None = None) -> int:
    """按姓名取得户ID，不存在则新建户。同名共用一户。"""
    name = (name or "").strip()
    if not name:
        raise ValueError("姓名不能为空")
    with transaction() as conn:
        row = conn.execute("SELECT id FROM households WHERE name=? ORDER BY id LIMIT 1", (name,)).fetchone()
        if row:
            return row["id"]
        cur = conn.execute(
            "INSERT INTO households (name,note,created_at) VALUES (?,?,?)",
            (name, note, now_str()),
        )
        return cur.lastrowid


def rename_household(hid: int, new_name: str) -> dict:
    """修改亲友户名，并同步手工/历史送出事件标题。"""
    new_name = (new_name or "").strip()
    if not new_name:
        raise ValueError("姓名不能为空")
    with transaction() as conn:
        row = conn.execute("SELECT id,name FROM households WHERE id=?", (hid,)).fetchone()
        if not row:
            raise ValueError("没有找到这一户")
        old_name = row["name"]
        if old_name == new_name:
            return {"hid": hid, "old_name": old_name, "new_name": new_name, "events": 0}
        duplicate = conn.execute(
            "SELECT id FROM households WHERE name=? AND id<>? LIMIT 1", (new_name, hid)
        ).fetchone()
        if duplicate:
            raise ValueError("已经有同名亲友户，可以改用合并")
        conn.execute("UPDATE households SET name=? WHERE id=?", (new_name, hid))
        events = conn.execute(
            "SELECT id,title,event_date,source FROM events "
            "WHERE is_own=0 AND title LIKE '赴%家·%'"
        ).fetchall()
        changed = 0
        for event in events:
            title = outgoing_event_title(new_name, event["title"])
            old_prefix = f"赴{old_name}家·"
            if not str(event["title"]).startswith(old_prefix):
                continue
            source = event["source"]
            if source and source.startswith("xls:out|"):
                source = f"xls:out|{new_name}|{event_occasion(event['title'])}|{event['event_date'] or ''}"
            conn.execute("UPDATE events SET title=?,source=? WHERE id=?", (title, source, event["id"]))
            changed += 1
        return {"hid": hid, "old_name": old_name, "new_name": new_name, "events": changed}


def merge_households(from_hid: int, to_hid: int) -> dict:
    """把源户的所有往来记录、成员、事件主家转移到目标户，然后删除源户。

    礼金记录始终独立保留，只是改挂到目标户名下；不做任何金额合并。
    """
    if from_hid == to_hid:
        raise ValueError("不能合并到同一户")
    with transaction() as conn:
        src = conn.execute("SELECT id,name FROM households WHERE id=?", (from_hid,)).fetchone()
        dst = conn.execute("SELECT id,name FROM households WHERE id=?", (to_hid,)).fetchone()
        if not src or not dst:
            raise ValueError("源户或目标户不存在")
        gifts = conn.execute("SELECT COUNT(*) n FROM gifts WHERE household_id=?", (from_hid,)).fetchone()["n"]
        members = conn.execute("SELECT COUNT(*) n FROM members WHERE household_id=?", (from_hid,)).fetchone()["n"]
        hosts = conn.execute("SELECT COUNT(*) n FROM events WHERE host_household_id=?", (from_hid,)).fetchone()["n"]
        conn.execute("UPDATE gifts SET household_id=? WHERE household_id=?", (to_hid, from_hid))
        conn.execute("UPDATE members SET household_id=? WHERE household_id=?", (to_hid, from_hid))
        conn.execute("UPDATE events SET host_household_id=? WHERE host_household_id=?", (to_hid, from_hid))
        conn.execute("DELETE FROM households WHERE id=?", (from_hid,))
        return {
            "from_hid": from_hid, "from_name": src["name"],
            "to_hid": to_hid, "to_name": dst["name"],
            "gifts": gifts, "members": members, "hosts": hosts,
        }


def delete_household(hid: int) -> dict | None:
    """删除户及其名下所有礼金记录、成员。返回被删的记录数等信息。不存在返回 None。"""
    with transaction() as conn:
        h = conn.execute("SELECT id,name FROM households WHERE id=?", (hid,)).fetchone()
        if not h:
            return None
        gifts = conn.execute("SELECT COUNT(*) n FROM gifts WHERE household_id=?", (hid,)).fetchone()["n"]
        members = conn.execute("SELECT COUNT(*) n FROM members WHERE household_id=?", (hid,)).fetchone()["n"]
        # 事件主家指向本户的置空（保留事件本身）
        hosts = conn.execute("SELECT COUNT(*) n FROM events WHERE host_household_id=?", (hid,)).fetchone()["n"]
        conn.execute("UPDATE events SET host_household_id=NULL WHERE host_household_id=?", (hid,))
        # 礼金、成员有外键 CASCADE，删户时自动清除；这里显式删除以便可控
        conn.execute("DELETE FROM gifts WHERE household_id=?", (hid,))
        conn.execute("DELETE FROM members WHERE household_id=?", (hid,))
        conn.execute("DELETE FROM households WHERE id=?", (hid,))
        return {"hid": hid, "name": h["name"], "gifts": gifts, "members": members, "hosts": hosts}


def create_own_event(title: str, event_type: str, event_date: str | None,
                     note: str | None, recorded_by: int | None) -> int:
    """我家办事：新建一场酒席（is_own=1）。"""
    title = (title or "").strip()
    if not title:
        raise ValueError("酒席名称不能为空")
    event_date = _validate_date(event_date, "办事日期")
    with transaction() as conn:
        cur = conn.execute(
            "INSERT INTO events (title,event_type,event_date,is_own,source,note,created_at) "
            "VALUES (?,?,?,1,?,?,?)",
            (title, event_type or None, event_date or None, "manual:own", note or None, now_str()),
        )
        return cur.lastrowid


def add_gift(hid: int, direction: str, amount: int, tea: int,
             gift_date: str | None, event_id: int | None, note: str | None,
             recorded_by: int | None, reason: str | None = None) -> int:
    """记一笔礼金（收到或送出）。"""
    if direction not in ("in", "out"):
        raise ValueError("方向不正确")
    amount = int(amount or 0)
    tea = int(tea or 0)
    if amount < 0 or tea < 0:
        raise ValueError("金额不能为负数")
    if amount > 100_000_000 or tea > 100_000_000:
        raise ValueError("金额填写过大")
    if amount == 0 and tea == 0:
        raise ValueError("金额不能为 0")
    gift_date = _validate_date(gift_date, "礼金日期")
    with transaction() as conn:
        household = conn.execute("SELECT name FROM households WHERE id=?", (hid,)).fetchone()
        if not household:
            raise ValueError("没有找到对应的亲友户")
        if event_id is not None:
            event = conn.execute("SELECT id FROM events WHERE id=?", (event_id,)).fetchone()
            if not event:
                raise ValueError("没有找到对应的事件")
        elif direction == "out" and (reason or "").strip():
            title = outgoing_event_title(household["name"], reason)
            existing = conn.execute(
                "SELECT id FROM events WHERE source='manual:out' AND title=? AND event_date IS ? ORDER BY id LIMIT 1",
                (title, gift_date or None),
            ).fetchone()
            if existing:
                event_id = existing["id"]
            else:
                cur = conn.execute(
                    "INSERT INTO events (title,event_type,event_date,is_own,source,note,created_at) "
                    "VALUES (?,?,?,0,?,?,?)",
                    (title, _guess_event_type(event_occasion(reason)), gift_date or None,
                     "manual:out", None, now_str()),
                )
                event_id = cur.lastrowid
        cur = conn.execute(
            "INSERT INTO gifts (event_id,household_id,direction,amount,tea_amount,gift_date,note,recorded_by,source,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (event_id, hid, direction, amount, tea, gift_date or None, note or None,
             recorded_by, "manual", now_str()),
        )
        return cur.lastrowid


def update_gift(gid: int, direction: str, amount: int, tea: int,
                gift_date: str | None, note: str | None, event_id: int | None) -> bool:
    """修改一笔礼金。"""
    if direction not in ("in", "out"):
        raise ValueError("方向不正确")
    amount = int(amount or 0)
    tea = int(tea or 0)
    if amount < 0 or tea < 0:
        raise ValueError("金额不能为负数")
    if amount > 100_000_000 or tea > 100_000_000:
        raise ValueError("金额填写过大")
    if amount == 0 and tea == 0:
        raise ValueError("金额不能为 0")
    gift_date = _validate_date(gift_date, "礼金日期")
    with transaction() as conn:
        row = conn.execute("SELECT id FROM gifts WHERE id=?", (gid,)).fetchone()
        if not row:
            return False
        if event_id is not None:
            event = conn.execute("SELECT id,is_own FROM events WHERE id=?", (event_id,)).fetchone()
            if not event:
                raise ValueError("没有找到对应的事件")
            if direction == "in" and not event["is_own"]:
                raise ValueError("这场办事不是我家办事，不能记为收到礼金")
            if direction == "out" and event["is_own"]:
                raise ValueError("我家办事的礼金应记为收到，不能改为送出")
        conn.execute(
            "UPDATE gifts SET direction=?,amount=?,tea_amount=?,gift_date=?,note=?,event_id=? WHERE id=?",
            (direction, amount, tea, gift_date or None, note or None, event_id, gid),
        )
        return True


def delete_gift(gid: int) -> bool:
    """删除一笔礼金。"""
    with transaction() as conn:
        cur = conn.execute("DELETE FROM gifts WHERE id=?", (gid,))
        return cur.rowcount > 0


def update_event(eid: int, title: str, event_type: str, event_date: str | None,
                 note: str | None, sync_gift_dates: bool = False) -> bool:
    """修改酒席信息。"""
    title = (title or "").strip()
    if not title:
        raise ValueError("酒席名称不能为空")
    event_date = _validate_date(event_date, "办事日期")
    with transaction() as conn:
        cur = conn.execute(
            "UPDATE events SET title=?,event_type=?,event_date=?,note=? WHERE id=?",
            (title, event_type or None, event_date or None, note or None, eid),
        )
        if cur.rowcount > 0 and sync_gift_dates:
            conn.execute("UPDATE gifts SET gift_date=? WHERE event_id=?", (event_date, eid))
        return cur.rowcount > 0


def delete_event(eid: int) -> bool:
    """删除一场办事；其下礼金记录一并删除，删除前自动备份。"""
    with get_conn() as conn:
        exists = conn.execute("SELECT id FROM events WHERE id=?", (eid,)).fetchone()
    if not exists:
        return False
    backup_db()
    with transaction() as conn:
        conn.execute("DELETE FROM gifts WHERE event_id=?", (eid,))
        cur2 = conn.execute("DELETE FROM events WHERE id=?", (eid,))
        return cur2.rowcount > 0


def mark_own_events() -> int:
    """把导入的自家大事标记为『我家办的』（精确匹配标题）。仅改标记，不改金额。"""
    # 先清掉早期模糊匹配误标的"赴XX家·接媳妇"等送出事件
    with transaction() as conn:
        conn.execute("UPDATE events SET is_own=0 WHERE title LIKE '赴%'")
    names = ("父亲七十大寿", "接媳妇", "添孙子", "生宝宝")
    with transaction() as conn:
        cur = conn.execute(
            "UPDATE events SET is_own=1 WHERE title IN (" + ",".join("?" for _ in names) + ")",
            names,
        )
        return cur.rowcount

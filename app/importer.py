"""历史 .xls 导入解析：四个工作表分别解析，输出规范化的礼金记录供预览与入库。"""
from __future__ import annotations

import re
import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import xlrd

from .naming import outgoing_event_title

# 事件固定映射：sheet 名 -> (事件标题, 事件类型, 默认日期)
SHEET_EVENTS = {
    "吃酒": (None, "其他", None),  # 送出，逐行按"姓名+事由"建事件
    "人情（父亲做寿）": ("父亲七十大寿", "寿宴", date(2013, 4, 30)),
    "人情（接媳妇）": ("接媳妇", "婚嫁", date(2021, 10, 2)),
    "添孙子": ("添孙子", "满月", date(2022, 7, 14)),
}
BABY_EVENT = ("生宝宝", "满月", date(2022, 7, 14))


@dataclass
class ParsedGift:
    direction: str          # out 送出 / in 收到
    name: str               # 对方姓名（原样，清洗后）
    amount: int             # 礼金/人情金额
    tea: int = 0            # 茶钱
    gift_date: str | None = None
    event_title: str | None = None
    event_type: str | None = None
    note: str = ""
    sheet: str = ""
    excel_row: int = 0
    event_is_own: bool | None = None
    event_note: str = ""
    source: str | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class Preview:
    gifts: list[ParsedGift]
    sheet_stats: dict
    warnings: list[str]
    total_out: int = 0
    total_in: int = 0
    total_gifts: int = 0
    skipped: list[str] = field(default_factory=list)
    similar_names: list[dict] = field(default_factory=list)  # 音同字不同待审核
    name_counts: dict = field(default_factory=dict)          # 每个姓名的出现次数

    def finish(self):
        self.total_out = sum(g.amount + g.tea for g in self.gifts if g.direction == "out")
        self.total_in = sum(g.amount + g.tea for g in self.gifts if g.direction == "in")
        self.total_gifts = len(self.gifts)
        return self


# ---------- 日期解析 ----------

DATE_RE = re.compile(r"^\s*(\d{4})\s*[-/年\.]\s*(\d{1,2})\s*[-/月\.]?\s*(\d{1,2})?")
MD_RE = re.compile(r"^\s*(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]")


def excel_serial_to_date(serial: float, datemode: int) -> date:
    return datetime(1899, 12, 30) + timedelta(days=float(serial))


def parse_date_cell(value, datemode: int, ctx_year: int | None) -> tuple[str | None, str | None]:
    """返回 (ISO日期或None, 警告或None)。"""
    if value is None or value == "":
        return None, None
    if isinstance(value, bool):
        return None, None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d"), None
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d"), None
    if isinstance(value, (int, float)):
        n = float(value)
        if 20000 <= n <= 60000:
            return excel_serial_to_date(n, datemode).strftime("%Y-%m-%d"), None
        return None, f"数字 {value} 不像日期序列号"

    s = str(value).strip()
    if not s:
        return None, None

    # 修正明显的录入错误
    fixed = s
    fixes = []
    m5 = re.match(r"^(\d{5})[-/]", s)
    if m5 and s.startswith("2002"):
        fixed = "2022" + s[5:]
        fixes.append(f"年份 {m5.group(1)} 修正为 2022")
    if fixed in ("2016/214",):
        fixed = "2016/2/14"; fixes.append("2016/214 解析为 2016-02-14")
    if re.match(r"^\d{4}/\d{1,2}/$", fixed):
        fixed = fixed + "1"; fixes.append("缺失日，按 1 日处理")
    if re.match(r"^\d{4}/\d{1,2}/0$", fixed):
        fixed = fixed[:-1] + "1"; fixes.append("日期为 0，按 1 日处理")
    parts = re.match(r"^(\d{4})/(\d{1,2})/(\d{1,2})/(\d{1,2})$", fixed)
    if parts:
        fixed = f"{parts.group(1)}/{parts.group(2)}/{parts.group(3)}"
        fixes.append("多余日期段已截断")

    m = DATE_RE.match(fixed)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3) or 1)
        try:
            return date(y, mo, d).isoformat(), ("；".join(fixes) or None)
        except ValueError:
            return None, f"非法日期 {s}"

    m = MD_RE.match(fixed)
    if m:
        mo, d = int(m.group(1)), int(m.group(2))
        y = ctx_year or datetime.now().year
        try:
            return date(y, mo, d).isoformat(), ("；".join(fixes + [f"仅月日，年份按上下文取 {y}"]) or None)
        except ValueError:
            return None, f"非法月日 {s}"

    return None, f"无法识别的日期文本 {s!r}"


# ---------- 金额与文本清洗 ----------

def to_int(value, warn_list: list[str], label: str) -> int:
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(round(float(value)))
    s = str(value).strip().replace(",", "").replace("，", "")
    num = re.sub(r"[^\d.\-]", "", s)
    if not num or num in ("-", ".", "-."):
        return 0
    try:
        v = float(num)
        if v != float(value if isinstance(value, (int, float)) else int(float(num))):
            warn_list.append(f"{label} 含非数字字符 {value!r}")
        return int(round(v))
    except (ValueError, TypeError):
        warn_list.append(f"{label} 无法解析 {value!r}")
        return 0


TOTAL_WORDS = ("合计", "总计", "小计", "共计")


def is_total_row(*cells) -> bool:
    for c in cells:
        if c is None:
            continue
        s = str(c).strip()
        if any(w in s for w in TOTAL_WORDS) and len(s) <= 8:
            return True
    return False


def clean_name(value) -> str:
    if value is None:
        return ""
    s = str(value).strip()
    s = re.sub(r"\s+", "", s)
    return s.strip("※*·。 ")


def split_tea_from_text(text: str) -> tuple[str, int]:
    """从事由文本里拆出 '茶100' 这样的茶钱。"""
    if not text:
        return "", 0
    s = str(text)
    m = re.search(r"茶\s*(\d+)", s)
    tea = int(m.group(1)) if m else 0
    if m:
        s = s[:m.start()] + s[m.end():]
        s = re.sub(r"[，,、\s]+", "", s)
    return s.strip(), tea


# ---------- 各工作表解析 ----------

def parse_sheet_out(sheet, datemode: int, warns: list[str]) -> list[ParsedGift]:
    """表1 吃酒：A时间 B姓名 C金额 D事由 E茶钱 F备注。空白日期向下填充。"""
    out: list[ParsedGift] = []
    last_date: str | None = None
    ctx_year: int | None = None
    for r in range(1, sheet.nrows):
        cells = [sheet.cell_value(r, c) if c < sheet.ncols else "" for c in range(6)]
        raw_name = cells[1]
        name = clean_name(raw_name)
        date_raw = cells[0]
        if not name:
            if any(str(c).strip() for c in cells):
                warns.append(f"吃酒 第{r+1}行 无姓名，已跳过")
            continue
        if is_total_row(raw_name, cells[0]):
            continue

        iso, w = parse_date_cell(date_raw, datemode, ctx_year)
        if iso:
            last_date = iso
            ctx_year = int(iso[:4])
        elif date_raw in (None, ""):
            iso = last_date  # 向下填充
        if w:
            warns.append(f"吃酒 第{r+1}行 {w}")

        amount = to_int(cells[2], warns, f"吃酒 第{r+1}行金额")
        if amount <= 0:
            warns.append(f"吃酒 第{r+1}行 金额为空或为0，已跳过")
            continue

        reason_raw = str(cells[3]).strip() if cells[3] is not None else ""
        reason, tea_in_reason = split_tea_from_text(reason_raw)
        tea_cell = to_int(cells[4], warns, f"吃酒 第{r+1}行茶钱") if len(cells) > 4 else 0
        tea = tea_cell or tea_in_reason
        note_parts = []
        if reason:
            note_parts.append(reason)
        if len(cells) > 5 and str(cells[5]).strip():
            note_parts.append(str(cells[5]).strip())
        remark = "；".join(note_parts)

        if "※" in str(raw_name) or "※" in str(cells[5] if len(cells) > 5 else ""):
            remark = (remark + "；重点标记").strip("；")

        # 姓名里混入事项：拆出人名，事项写入事由
        m = re.match(r"^(.{2,6}?)(生日|结婚|去世|出嫁|生子|满月)$", name)
        if m:
            remark = (remark + f"；{m.group(2)}").strip("；")
            name = m.group(1)

        g = ParsedGift(
            direction="out", name=name, amount=amount, tea=tea,
            gift_date=iso, event_title=reason or None, event_type=None,
            note=remark, sheet="吃酒", excel_row=r + 1,
        )
        if not iso:
            g.warnings.append("无日期")
        out.append(g)
    return out


def parse_sheet_in_simple(sheet, sheet_name: str, datemode: int, warns: list[str],
                          title: str, etype: str, default_date: date,
                          name_col: int = 1, amount_col: int = 2, tea_col: int | None = None,
                          start_row: int = 1, date_col: int | None = 0) -> list[ParsedGift]:
    out: list[ParsedGift] = []
    last_date: str | None = None
    ctx_year = default_date.year if default_date else None
    for r in range(start_row, sheet.nrows):
        def cell(c):
            return sheet.cell_value(r, c) if c < sheet.ncols else ""
        raw_name = cell(name_col)
        name = clean_name(raw_name)
        if not name:
            continue
        if is_total_row(raw_name, cell(name_col - 1), cell(name_col + 1)):
            continue
        if name.startswith("合计") or name.endswith("："):
            continue

        if date_col is None:
            # 该表无日期列（如"添孙子"的 A 列是序号），整表统一用事件默认日期
            iso = default_date.isoformat() if default_date else None
        else:
            iso, w = parse_date_cell(cell(date_col), datemode, ctx_year)
            if iso:
                last_date = iso
            elif cell(date_col) in (None, ""):
                iso = last_date or (default_date.isoformat() if default_date else None)
            if w:
                warns.append(f"{sheet_name} 第{r+1}行 {w}")

        amount = to_int(cell(amount_col), warns, f"{sheet_name} 第{r+1}行金额")
        tea = to_int(cell(tea_col), warns, f"{sheet_name} 第{r+1}行茶钱") if tea_col is not None else 0
        if amount <= 0 and tea <= 0:
            continue

        out.append(ParsedGift(
            direction="in", name=name, amount=amount, tea=tea,
            gift_date=iso, event_title=title, event_type=etype,
            sheet=sheet_name, excel_row=r + 1,
        ))
    return out


def parse_sheet_jiexifu(sheet, datemode: int, warns: list[str]) -> list[ParsedGift]:
    """表3 接媳妇：A时间 B姓名 C人情 D茶；行1标题、行2列头；末尾'生宝宝'小节。"""
    out: list[ParsedGift] = []
    last_date: str | None = None
    ctx_year = 2021
    current_title, current_type, current_default = SHEET_EVENTS["人情（接媳妇）"]
    for r in range(2, sheet.nrows):
        def cell(c):
            return sheet.cell_value(r, c) if c < sheet.ncols else ""
        a0 = str(cell(0)).strip() if cell(0) is not None else ""
        # 小节标题，如"生宝宝"
        if a0 and clean_name(a0) == "生宝宝" and str(cell(1)).strip() == "":
            current_title, current_type, current_default = BABY_EVENT
            last_date = current_default.isoformat()
            warns.append(f"接媳妇 第{r+1}行 检测到小节标题'生宝宝'，后续记录归入该事件")
            continue

        raw_name = cell(1)
        name = clean_name(raw_name)
        if not name:
            continue
        if is_total_row(raw_name, cell(1), cell(2)) or "合计" in name:
            continue

        iso, w = parse_date_cell(cell(0), datemode, ctx_year)
        if iso:
            last_date = iso
            ctx_year = int(iso[:4])
        elif cell(0) in (None, ""):
            iso = last_date or (current_default.isoformat() if current_default else None)
        if w:
            warns.append(f"接媳妇 第{r+1}行 {w}")

        amount = to_int(cell(2), warns, f"接媳妇 第{r+1}行人情")
        tea = to_int(cell(3), warns, f"接媳妇 第{r+1}行茶钱")
        if amount <= 0 and tea <= 0:
            continue
        g = ParsedGift(
            direction="in", name=name, amount=amount, tea=tea,
            gift_date=iso, event_title=current_title, event_type=current_type,
            sheet="人情（接媳妇）", excel_row=r + 1,
        )
        if amount <= 0:
            g.note = "只上茶"
        out.append(g)
    return out


class _XlsxSheet:
    """把 openpyxl 工作表适配成 xlrd 的取数接口（nrows/ncols/cell_value）。"""
    def __init__(self, ws):
        self.name = ws.title
        self.nrows = ws.max_row or 0
        self.ncols = ws.max_column or 0
        self._ws = ws

    def cell_value(self, r: int, c: int):
        if r >= self.nrows or c >= self.ncols:
            return ""
        return self._ws.cell(row=r + 1, column=c + 1).value


def parse_export_detail(sheet, datemode: int, warns: list[str]) -> list[ParsedGift]:
    """解析本程序导出的「礼金明细」表，用于备份恢复。
    前 10 列保持旧版格式，新增归属、事件日期、事件备注三列以完整恢复事件信息。"""
    out: list[ParsedGift] = []
    for r in range(1, sheet.nrows):
        def cell(c):
            return sheet.cell_value(r, c) if c < sheet.ncols else ""
        name = clean_name(cell(3))
        if not name or is_total_row(name, cell(2)):
            continue
        raw_dir = str(cell(4) or "").strip()
        if raw_dir == "送出":
            direction = "out"
        elif raw_dir == "收到":
            direction = "in"
        else:
            warns.append(f"礼金明细 第{r+1}行 方向无法识别（{raw_dir}），已跳过")
            continue
        amount = to_int(cell(5), warns, f"礼金明细 第{r+1}行礼金")
        tea = to_int(cell(6), warns, f"礼金明细 第{r+1}行茶钱")
        if amount <= 0 and tea <= 0:
            continue
        iso, w = parse_date_cell(cell(0), datemode, None)
        if w:
            warns.append(f"礼金明细 第{r+1}行 {w}")
        raw_title = str(cell(2) or "").strip() or None
        event_title = outgoing_event_title(name, raw_title) if direction == "out" and raw_title else raw_title
        ownership = str(cell(10) or "").strip()
        event_is_own = True if ownership == "我家办事" else (False if ownership == "别人家" else None)
        source_label = str(cell(9) or "").strip()
        out.append(ParsedGift(
            direction=direction, name=name, amount=amount, tea=tea,
            gift_date=iso, event_title=event_title,
            event_type=str(cell(1) or "").strip() or None,
            note=str(cell(8) or "").strip(), sheet="礼金明细", excel_row=r + 1,
            event_is_own=event_is_own,
            event_note=str(cell(12) or "").strip(),
            source="manual:restore" if source_label == "日常记账" else None,
        ))
    return out


# 导出文件里由明细派生的统计表，恢复时跳过，避免重复计算
EXPORT_DERIVED_SHEETS = {"亲友名录", "事件列表", "往来汇总"}


def parse_file(path: str | Path) -> Preview:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"找不到文件：{path}")
    suffix = path.suffix.lower()
    if suffix == ".xlsx":
        from openpyxl import load_workbook
        wb = load_workbook(str(path), data_only=True)
        book_sheets = [_XlsxSheet(ws) for ws in wb.worksheets]
        datemode = 0
    else:
        book = xlrd.open_workbook(str(path))
        book_sheets = book.sheets()
        datemode = book.datemode
    warns: list[str] = []
    gifts: list[ParsedGift] = []
    sheet_stats: dict = {}

    for sheet in book_sheets:
        name = sheet.name.strip()
        if name == "礼金明细":
            rows = parse_export_detail(sheet, datemode, warns)
        elif name in EXPORT_DERIVED_SHEETS:
            warns.append(f"{name} 为派生统计表，恢复时跳过（数据取自礼金明细）")
            sheet_stats[name] = {"rows": 0, "skipped": "派生统计表"}
            continue
        elif name == "吃酒":
            rows = parse_sheet_out(sheet, datemode, warns)
        elif name == "人情（父亲做寿）":
            t, et, d = SHEET_EVENTS[name]
            rows = parse_sheet_in_simple(sheet, name, datemode, warns, t, et, d, 1, 2, None, 1)
        elif name == "人情（接媳妇）":
            rows = parse_sheet_jiexifu(sheet, datemode, warns)
        elif name == "添孙子":
            t, et, d = SHEET_EVENTS[name]
            # 表4 A 列是序号不是日期，date_col=None 表示整表用事件默认日期
            rows = parse_sheet_in_simple(sheet, name, datemode, warns, t, et, d, 1, 2, None, 2, date_col=None)
        else:
            warns.append(f"未知工作表 {name!r}，已跳过")
            sheet_stats[name] = {"rows": 0, "skipped": "未知工作表"}
            continue
        gifts.extend(rows)
        sheet_stats[name] = {
            "rows": len(rows),
            "out": sum(g.amount + g.tea for g in rows if g.direction == "out"),
            "in": sum(g.amount + g.tea for g in rows if g.direction == "in"),
        }

    preview = Preview(gifts=gifts, sheet_stats=sheet_stats, warnings=warns).finish()

    # 姓名出现次数
    counts: dict[str, int] = {}
    for g in gifts:
        if g.name:
            counts[g.name] = counts.get(g.name, 0) + 1
    preview.name_counts = counts

    # 音同字不同检测：拼音完全相同但汉字不同的姓名分组，供人工审核（不自动合并）
    try:
        from collections import defaultdict
        from pypinyin import lazy_pinyin
        by_pinyin: dict[str, set[str]] = defaultdict(set)
        for nm in counts:
            syllables = lazy_pinyin(nm)
            py = "".join(syllables).lower()
            # 拼音 + 音节数一起做 key，避免"袁杰"(2音节)与"袁继俄"(3音节)误判为同音
            key = f"{len(syllables)}:{py}"
            if len(nm) >= 2 and py:
                by_pinyin[key].add(nm)
        groups = []
        for key, names in by_pinyin.items():
            py = key.split(":", 1)[1]
            if len(names) > 1:
                groups.append({
                    "pinyin": py,
                    "names": sorted(names),
                    "counts": {n: counts[n] for n in sorted(names)},
                })
        groups.sort(key=lambda x: -sum(x["counts"].values()))
        preview.similar_names = groups
    except Exception as exc:  # 拼音库异常不应阻断解析
        preview.warnings.append(f"相似名检测跳过：{exc}")

    # 记录级警告汇总进预览
    for g in gifts:
        for w in g.warnings:
            preview.warnings.append(f"{g.sheet} 第{g.excel_row}行 {w}")
    return preview


def import_content_hash(gifts: list[ParsedGift]) -> str:
    """按解析后的业务内容生成指纹，同一批数据换文件名也能识别。"""
    rows = []
    for g in gifts:
        title = outgoing_event_title(g.name, g.event_title) if g.direction == "out" else (g.event_title or "")
        rows.append([
            g.direction, g.name, g.amount, g.tea, g.gift_date or "", title,
            g.event_type or "", g.note or "", g.event_is_own,
        ])
    payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":"), sort_keys=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()

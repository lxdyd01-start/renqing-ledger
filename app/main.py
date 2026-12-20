"""家庭随礼帐簿 Web 服务入口。"""
from __future__ import annotations

import os
import json
import sys
import tempfile
import hashlib
import uuid
import threading
import time
from pathlib import Path

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from .db import (init_db, verify_login, create_session, user_by_token,
                 delete_session, change_password, backup_db, clear_all_data,
                 cleanup_old_backups, import_batch_by_fingerprint, record_import_batch,
                 list_backups, restore_backup, delete_manual_backup, BACKUP_DIR)
from .importer import parse_file, import_content_hash
from .repository import (commit_import, existing_gift_count, stats_overview, person_summary,
                         person_detail, event_list, event_detail, year_stats,
                         search_households, ensure_household, merge_households, delete_household,
                         create_own_event, add_gift,
                         update_gift, delete_gift, update_event, delete_event, mark_own_events,
                         analyze_import_duplicates, recent_gifts, outgoing_gifts, rename_household)
from .exporter import build_workbook, export_stat
from . import version as app_info
from fastapi.responses import StreamingResponse
from urllib.parse import quote

def _static_dir() -> Path:
    """定位网页静态资源目录。

    - Android：run_mobile 在启动时把 static 复制到私有目录并设 RQ_STATIC_DIR，优先使用；
    - Windows exe：资源在临时目录 _MEIPASS 中；
    - 开发调试：源码目录。

    后两种行为与改动前完全一致。
    """
    env_dir = os.environ.get("RQ_STATIC_DIR")
    if env_dir:
        return Path(env_dir)
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass) / "static"
    return Path(__file__).resolve().parent / "static"

STATIC_DIR = _static_dir()

app = FastAPI(title=app_info.APP_NAME, version=app_info.APP_VERSION)
init_db()
cleanup_old_backups()  # 启动时清理超过 30 天的备份到回收站
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# 预览缓存：上传后可先预览，确认入库时用同一份解析结果（避免二次上传）
_preview_cache: dict[str, dict] = {}

# 连续输错密码后的短时限制，仅保存在当前进程内。
_LOGIN_WINDOW_SECONDS = 300
_LOGIN_MAX_FAILURES = 5
_login_lock = threading.Lock()
_login_failures: dict[str, list[float]] = {}


def _login_key(request: Request) -> str:
    return request.client.host if request.client else "local"


def _login_retry_after(key: str) -> int:
    now = time.monotonic()
    with _login_lock:
        recent = [stamp for stamp in _login_failures.get(key, []) if now - stamp < _LOGIN_WINDOW_SECONDS]
        if recent:
            _login_failures[key] = recent
        else:
            _login_failures.pop(key, None)
        if len(recent) < _LOGIN_MAX_FAILURES:
            return 0
        return max(1, int(_LOGIN_WINDOW_SECONDS - (now - recent[0])) + 1)


def _record_login_failure(key: str) -> None:
    now = time.monotonic()
    with _login_lock:
        recent = [stamp for stamp in _login_failures.get(key, []) if now - stamp < _LOGIN_WINDOW_SECONDS]
        recent.append(now)
        _login_failures[key] = recent


def _clear_login_failures(key: str) -> None:
    with _login_lock:
        _login_failures.pop(key, None)


def _current_user(request: Request) -> dict | None:
    return user_by_token(request.cookies.get("rq_token"))


def _require_user(request: Request) -> dict | None:
    return _current_user(request)


@app.get("/", response_class=HTMLResponse)
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
def health():
    """轻量健康检查，供 exe 启动器判断是否已有实例在运行（无需登录）。"""
    return {"app": "gift_ledger", "ok": True, "version": app_info.APP_VERSION}


@app.get("/api/about")
def about(request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    return {
        "name": app_info.APP_NAME,
        "version": app_info.APP_VERSION,
        "release_date": app_info.APP_RELEASE_DATE,
        "intro": app_info.APP_INTRO,
        "developer": app_info.DEVELOPER,
        "email": app_info.CONTACT_EMAIL,
        "qq": app_info.CONTACT_QQ,
        "homepage": app_info.HOMEPAGE,
        "license": app_info.LICENSE_TEXT,
        "support_channel": app_info.SUPPORT_CHANNEL,
        "support_qr": app_info.SUPPORT_QR_URL,
        "privacy": list(app_info.PRIVACY_POINTS),
        "changelog": list(app_info.CHANGELOG),
    }


@app.get("/manifest.json")
def manifest():
    return FileResponse(STATIC_DIR / "manifest.json", media_type="application/json")


@app.get("/sw.js")
def service_worker():
    return FileResponse(STATIC_DIR / "sw.js", media_type="application/javascript")


# ---------- 登录 ----------

@app.post("/api/login")
async def login(request: Request):
    key = _login_key(request)
    retry_after = _login_retry_after(key)
    if retry_after:
        return JSONResponse(
            {"ok": False, "msg": f"密码输错次数较多，请 {max(1, (retry_after + 59) // 60)} 分钟后再试"},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )
    data = await request.json()
    user = verify_login(str(data.get("username", "")), str(data.get("password", "")))
    if not user:
        _record_login_failure(key)
        return JSONResponse({"ok": False, "msg": "账号或密码错误"}, status_code=401)
    _clear_login_failures(key)
    token = create_session(user["id"])
    resp = JSONResponse({"ok": True, "user": user})
    resp.set_cookie("rq_token", token, httponly=True, samesite="lax", max_age=60 * 60 * 24 * 30)
    return resp


@app.post("/api/logout")
def logout(request: Request):
    delete_session(request.cookies.get("rq_token"))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("rq_token")
    return resp


@app.get("/api/me")
def me(request: Request):
    user = _current_user(request)
    return {"user": user}


@app.post("/api/change-password")
async def change_pw(request: Request):
    user = _require_user(request)
    if not user:
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    data = await request.json()
    try:
        ok = change_password(user["id"], str(data.get("old", "")), str(data.get("new", "")))
    except ValueError as exc:
        return JSONResponse({"ok": False, "msg": str(exc)}, status_code=400)
    return {"ok": ok, "msg": "密码已修改" if ok else "原密码不正确"}


@app.post("/api/clear-all")
def clear_all(request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    backup_path = backup_db()  # 不可逆操作，先备份
    counts = clear_all_data()
    return {"ok": True, "backup": backup_path, "counts": counts}


@app.post("/api/shutdown")
def shutdown(request: Request):
    """仅 exe 打包环境可用：关闭程序。开发调试时调用不会真的退出。"""
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    if not getattr(sys, "frozen", False):
        return {"ok": True, "msg": "开发模式未退出（仅 exe 中生效）"}
    import threading, os
    threading.Timer(0.8, lambda: os._exit(0)).start()
    return {"ok": True, "msg": "程序即将退出"}


# ---------- 导入预览与入库 ----------

@app.post("/api/import/preview")
async def import_preview(request: Request, file: UploadFile = File(...)):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".xls", ".xlsx"):
        return JSONResponse({"ok": False, "msg": "请上传 .xls 或 .xlsx 文件"}, status_code=400)
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        content = await file.read()
        tmp.write(content)
        tmp_path = tmp.name
    try:
        preview = parse_file(tmp_path)
    except Exception as exc:
        return JSONResponse({"ok": False, "msg": f"解析失败：{exc}"}, status_code=400)
    finally:
        Path(tmp_path).unlink(missing_ok=True)

    token = uuid.uuid4().hex
    content_hash = import_content_hash(preview.gifts)
    _preview_cache[token] = {
        "preview": preview,
        "content_hash": content_hash,
        "filename": file.filename or "",
    }
    while len(_preview_cache) > 20:
        _preview_cache.pop(next(iter(_preview_cache)))
    duplicates = analyze_import_duplicates(preview.gifts)
    duplicate_import = import_batch_by_fingerprint(content_hash)

    gifts = [{
        "direction": g.direction, "name": g.name, "amount": g.amount, "tea": g.tea,
        "date": g.gift_date, "event": g.event_title, "note": g.note,
        "sheet": g.sheet, "row": g.excel_row,
    } for g in preview.gifts]

    return {
        "ok": True, "token": token,
        "sheet_stats": preview.sheet_stats,
        "total_gifts": preview.total_gifts,
        "total_out": preview.total_out,
        "total_in": preview.total_in,
        "warnings": preview.warnings,
        "similar_names": preview.similar_names,
        "gifts": gifts,
        "existing_count": existing_gift_count(),
        "duplicate_rows": duplicates["matching_rows"],
        "duplicate_import": duplicate_import,
    }


@app.post("/api/import/commit")
async def import_commit(request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    data = await request.json()
    token = str(data.get("token", ""))
    preview_item = _preview_cache.get(token)
    if not preview_item:
        return JSONResponse({"ok": False, "msg": "预览已失效，请重新上传预览"}, status_code=400)
    # 库非空时允许追加导入（前端已二次确认），不覆盖原有数据。
    existing = existing_gift_count()

    merge_map = data.get("merge_map") or {}
    user = _current_user(request)
    skip_duplicates = bool(data.get("skip_duplicates", True))
    result = commit_import(preview_item["preview"].gifts, merge_map,
                           user["id"] if user else None, do_backup=True,
                           skip_duplicates=skip_duplicates)
    record_import_batch(preview_item["content_hash"], preview_item["filename"], result["gifts"])
    _preview_cache.pop(token, None)
    return {"ok": True, "existing_count": existing, **result}


# ---------- 概览与查询 ----------

@app.get("/api/overview")
def overview(request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    return stats_overview()


@app.get("/api/recent")
def recent(request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    return recent_gifts(5)


@app.get("/api/outgoing-gifts")
def daily_outgoing_gifts(request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    return outgoing_gifts()


@app.get("/api/persons")
def persons(request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    return person_summary()


@app.post("/api/backup")
def do_backup(request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    path = backup_db("manual")
    return {"ok": True, "path": path, "filename": Path(path).name}


@app.get("/api/backups")
def backups(request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    items = list_backups()
    return {"backups": items, "last_backup": items[0] if items else None}


@app.post("/api/backups/{filename}/restore")
def backup_restore(filename: str, request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    try:
        result = restore_backup(filename)
    except ValueError as exc:
        return JSONResponse({"ok": False, "msg": str(exc)}, status_code=400)
    return {"ok": True, **result}


@app.delete("/api/backups/{filename}")
def backup_delete(filename: str, request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    try:
        result = delete_manual_backup(filename)
    except ValueError as exc:
        return JSONResponse({"ok": False, "msg": str(exc)}, status_code=400)
    return {"ok": True, **result}


@app.get("/api/backups/{filename}/download")
def backup_download(filename: str, request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    if Path(filename).name != filename or not filename.startswith("ledger_") or not filename.endswith(".db"):
        return JSONResponse({"ok": False, "msg": "备份文件名不正确"}, status_code=400)
    path = (BACKUP_DIR / filename).resolve()
    if path.parent != BACKUP_DIR.resolve() or not path.exists():
        return JSONResponse({"ok": False, "msg": "没有找到这个备份"}, status_code=404)
    return FileResponse(path, media_type="application/octet-stream", filename=filename)


# ---------- 功能③：查询与统计 ----------

@app.get("/api/person/{hid}")
def get_person(hid: int, request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    d = person_detail(hid)
    return d if d else JSONResponse({"ok": False, "msg": "未找到该户"}, status_code=404)


@app.get("/api/events")
def get_events(request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    return event_list()


@app.get("/api/event/{eid}")
def get_event(eid: int, request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    d = event_detail(eid)
    return d if d else JSONResponse({"ok": False, "msg": "未找到该事件"}, status_code=404)


@app.get("/api/year-stats")
def get_year_stats(request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    return year_stats()


# ---------- 功能④：日常随手记 ----------

def _uid(request: Request) -> int | None:
    u = _current_user(request)
    return u["id"] if u else None


@app.get("/api/households/search")
def household_search(request: Request, q: str = ""):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    return search_households(q)


@app.post("/api/households")
async def household_create(request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    data = await request.json()
    name = str(data.get("name", "")).strip()
    if not name:
        return JSONResponse({"ok": False, "msg": "姓名不能为空"}, status_code=400)
    hid = ensure_household(name, str(data.get("note") or "") or None)
    return {"ok": True, "hid": hid, "name": name}


@app.post("/api/households/{hid}/rename")
async def household_rename(hid: int, request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    data = await request.json()
    try:
        result = rename_household(hid, str(data.get("name", "")))
    except ValueError as exc:
        return JSONResponse({"ok": False, "msg": str(exc)}, status_code=400)
    return {"ok": True, **result}


@app.post("/api/households/merge")
async def household_merge(request: Request):
    """合并亲友户：把源户的所有往来记录转移到目标户，并删除源户。合并前自动备份。"""
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    data = await request.json()
    try:
        from_hid = int(data.get("from_hid"))
        to_hid = int(data.get("to_hid"))
    except (ValueError, TypeError):
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)
    try:
        backup_db()  # 合并是不可逆操作，先备份
        result = merge_households(from_hid, to_hid)
    except ValueError as exc:
        return JSONResponse({"ok": False, "msg": str(exc)}, status_code=400)
    return {"ok": True, **result}


@app.delete("/api/households/{hid}")
def household_remove(hid: int, request: Request):
    """删除亲友户及其名下所有礼金记录。删除前自动备份。"""
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    backup_db()  # 删除是不可逆操作，先备份
    result = delete_household(hid)
    return {"ok": True, **result} if result else JSONResponse({"ok": False, "msg": "户不存在"}, status_code=404)


@app.post("/api/own-event")
async def own_event_create(request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    data = await request.json()
    try:
        eid = create_own_event(
            str(data.get("title", "")), str(data.get("event_type") or ""),
            str(data.get("event_date") or "") or None,
            str(data.get("note") or "") or None, _uid(request))
    except ValueError as exc:
        return JSONResponse({"ok": False, "msg": str(exc)}, status_code=400)
    return {"ok": True, "eid": eid}


@app.post("/api/gifts")
async def gift_create(request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    data = await request.json()
    name = str(data.get("name", "")).strip()
    if not name:
        return JSONResponse({"ok": False, "msg": "姓名不能为空"}, status_code=400)
    hid = data.get("hid")
    try:
        hid = int(hid) if hid else ensure_household(name)
        gid = add_gift(
            hid, str(data.get("direction", "")),
            int(data.get("amount") or 0), int(data.get("tea") or 0),
            str(data.get("gift_date") or "") or None,
            int(data["event_id"]) if data.get("event_id") else None,
            str(data.get("note") or "") or None, _uid(request),
            str(data.get("reason") or "") or None)
    except (ValueError, TypeError) as exc:
        return JSONResponse({"ok": False, "msg": str(exc)}, status_code=400)
    return {"ok": True, "gid": gid, "hid": hid}


@app.get("/api/gift/{gid}")
def gift_get(gid: int, request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    from .db import get_conn as _gc
    with _gc() as conn:
        r = conn.execute(
            "SELECT g.id,g.household_id,g.event_id,g.direction,g.amount,g.tea_amount,g.gift_date,g.note, "
            "h.name AS pname, e.title AS event_title "
            "FROM gifts g LEFT JOIN households h ON h.id=g.household_id "
            "LEFT JOIN events e ON e.id=g.event_id WHERE g.id=?", (gid,)
        ).fetchone()
        if not r:
            return JSONResponse({"ok": False, "msg": "记录不存在"}, status_code=404)
        return {"ok": True, "gift": {
            "id": r["id"], "hid": r["household_id"], "event_id": r["event_id"],
            "name": r["pname"], "direction": r["direction"],
            "amount": r["amount"], "tea": r["tea_amount"],
            "date": r["gift_date"], "note": r["note"], "event": r["event_title"],
        }}


@app.put("/api/gifts/{gid}")
async def gift_update(gid: int, request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    data = await request.json()
    try:
        ok = update_gift(
            gid, str(data.get("direction", "")),
            int(data.get("amount") or 0), int(data.get("tea") or 0),
            str(data.get("gift_date") or "") or None,
            str(data.get("note") or "") or None,
            int(data["event_id"]) if data.get("event_id") else None)
    except (ValueError, TypeError) as exc:
        return JSONResponse({"ok": False, "msg": str(exc)}, status_code=400)
    return {"ok": ok} if ok else JSONResponse({"ok": False, "msg": "记录不存在"}, status_code=404)


@app.delete("/api/gifts/{gid}")
def gift_remove(gid: int, request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    return {"ok": delete_gift(gid)}


@app.put("/api/events/{eid}")
async def event_update(eid: int, request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    data = await request.json()
    try:
        ok = update_event(
            eid, str(data.get("title", "")), str(data.get("event_type") or ""),
            str(data.get("event_date") or "") or None,
            str(data.get("note") or "") or None,
            bool(data.get("sync_gift_dates", False)))
    except ValueError as exc:
        return JSONResponse({"ok": False, "msg": str(exc)}, status_code=400)
    return {"ok": ok} if ok else JSONResponse({"ok": False, "msg": "事件不存在"}, status_code=404)


@app.delete("/api/events/{eid}")
def event_remove(eid: int, request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    return {"ok": delete_event(eid)}


@app.post("/api/mark-own-events")
def mark_own(request: Request):
    """一次性把导入的三件自家大事标记为『我家办的』（幂等）。"""
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    return {"ok": True, "updated": mark_own_events()}


# ---------- Excel 导出 ----------

def _export_filters(request: Request) -> dict:
    qp = request.query_params
    return {
        "name": qp.get("name", ""), "event": qp.get("event", ""),
        "direction": qp.get("direction", ""),
        "date_from": qp.get("date_from", ""), "date_to": qp.get("date_to", ""),
        "event_type": qp.get("event_type", ""), "own": qp.get("own", ""),
        "amount_min": qp.get("amount_min", ""), "amount_max": qp.get("amount_max", ""),
        "source": qp.get("source", ""),
    }


@app.get("/api/export/stat")
def export_stat_api(request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    return export_stat(_export_filters(request))


@app.get("/api/export")
def export_excel(request: Request):
    if not _require_user(request):
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    filters = _export_filters(request)
    bio, stat = build_workbook(filters)
    from datetime import datetime
    fname = "家庭随礼帐簿_" + datetime.now().strftime("%Y%m%d") + ".xlsx"
    return StreamingResponse(
        bio,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}",
            "X-Export-Stat": quote(json.dumps(stat, ensure_ascii=False)),
        },
    )

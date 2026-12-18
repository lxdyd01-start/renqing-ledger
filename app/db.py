"""数据库层：表结构、连接管理、初始账户与通用查询。"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from .naming import event_occasion, normalize_outgoing_title, outgoing_event_title

def _app_dir() -> Path:
    """决定数据放在哪里。

    - Android：run_mobile.py 会设置 RQ_DATA_DIR 指向 App 私有目录，优先使用；
    - Windows exe：frozen 时跟随 exe 所在目录；
    - 开发调试：源码根目录。

    后两种行为与改动前完全一致。
    """
    env_dir = os.environ.get("RQ_DATA_DIR")
    if env_dir:
        return Path(env_dir)
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _is_mobile() -> bool:
    """Android 入口设置 RQ_MOBILE=1，用于选择平台相关的清理策略。"""
    return os.environ.get("RQ_MOBILE") == "1"

BASE_DIR = _app_dir()
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "ledger.db"
BACKUP_DIR = BASE_DIR / "backups"


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    iterations = 120_000
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, iterations, salt, digest = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), int(iterations))
        return hmac.compare_digest(dk.hex(), digest)
    except Exception:
        return False


def get_conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


@contextmanager
def transaction():
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    display_name TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS import_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint TEXT NOT NULL UNIQUE,
    filename TEXT,
    gift_count INTEGER NOT NULL DEFAULT 0,
    imported_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS households (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    note TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_households_name ON households(name);

CREATE TABLE IF NOT EXISTS members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    household_id INTEGER NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    title TEXT,
    note TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_members_household ON members(household_id);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    event_type TEXT,
    event_date TEXT,
    host_household_id INTEGER REFERENCES households(id) ON DELETE SET NULL,
    is_own INTEGER NOT NULL DEFAULT 0,
    source TEXT,
    note TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_date ON events(event_date);

CREATE TABLE IF NOT EXISTS gifts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER REFERENCES events(id) ON DELETE SET NULL,
    household_id INTEGER NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    member_id INTEGER REFERENCES members(id) ON DELETE SET NULL,
    direction TEXT NOT NULL CHECK(direction IN ('in','out')),
    amount INTEGER NOT NULL DEFAULT 0,
    tea_amount INTEGER NOT NULL DEFAULT 0,
    gift_date TEXT,
    note TEXT,
    recorded_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    source TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_gifts_household ON gifts(household_id);
CREATE INDEX IF NOT EXISTS idx_gifts_event ON gifts(event_id);
CREATE INDEX IF NOT EXISTS idx_gifts_direction ON gifts(direction);
CREATE INDEX IF NOT EXISTS idx_gifts_date ON gifts(gift_date);
"""


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    with transaction() as conn:
        conn.executescript(SCHEMA)
        # 兼容旧库：补 is_own 列（默认 0，不影响已有数据）
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(events)")}
        if "is_own" not in cols:
            conn.execute("ALTER TABLE events ADD COLUMN is_own INTEGER NOT NULL DEFAULT 0")
        count = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
        if count == 0:
            # 初始账户，首次登录后应及时修改密码
            conn.execute(
                "INSERT INTO users (username,password_hash,display_name,created_at) VALUES (?,?,?,?)",
                ("admin", hash_password("123456"), "管理员", now_str()),
            )
    normalize_imported_event_titles()


def row_to_dict(row: sqlite3.Row) -> dict:
    return dict(row)


def create_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    with transaction() as conn:
        conn.execute(
            "INSERT INTO sessions (token,user_id,created_at) VALUES (?,?,?)",
            (token, user_id, now_str()),
        )
    return token


def user_by_token(token: str | None) -> dict | None:
    if not token:
        return None
    cutoff = (datetime.now() - timedelta(days=SESSION_TTL_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT u.id,u.username,u.display_name,u.password_hash,s.created_at AS session_created "
            "FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=?",
            (token,),
        ).fetchone()
        if not row:
            return None
        if row["session_created"] < cutoff:
            conn.execute("DELETE FROM sessions WHERE token=?", (token,))
            conn.commit()
            return None
        return {
            "id": row["id"], "username": row["username"], "display_name": row["display_name"],
            "password_is_default": verify_password("123456", row["password_hash"]),
        }


def delete_session(token: str | None) -> None:
    if not token:
        return
    with transaction() as conn:
        conn.execute("DELETE FROM sessions WHERE token=?", (token,))


def verify_login(username: str, password: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if row and verify_password(password, row["password_hash"]):
            return {
                "id": row["id"], "username": row["username"], "display_name": row["display_name"],
                "password_is_default": verify_password("123456", row["password_hash"]),
            }
        return None


def change_password(user_id: int, old: str, new: str) -> bool:
    if len(new) < 8:
        raise ValueError("新密码至少需要 8 位")
    if new == old:
        raise ValueError("新密码不能和原密码相同")
    with transaction() as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id=?", (user_id,)).fetchone()
        if not row or not verify_password(old, row["password_hash"]):
            return False
        conn.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(new), user_id))
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        return True


BACKUP_RETENTION_DAYS = 30
SESSION_TTL_DAYS = 30


def _backup_kind_and_time(path: Path) -> tuple[str, datetime] | None:
    raw = path.stem[len("ledger_"):]
    kind = "auto"
    stamp = None
    if raw.startswith("manual_"):
        kind, stamp = "manual", raw[len("manual_"):]
    elif raw.startswith("auto_"):
        stamp = raw[len("auto_"):]
    else:
        stamp = raw
    if not stamp or len(stamp) < 15:
        return None
    try:
        return kind, datetime.strptime(stamp[:15], "%Y%m%d_%H%M%S")
    except ValueError:
        return None


def cleanup_old_backups(retention_days: int = BACKUP_RETENTION_DAYS) -> list[str]:
    """把超过保留期的备份移到系统回收站，返回被清理的文件名列表。"""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    cutoff = datetime.now() - timedelta(days=retention_days)
    trashed = []
    for path in BACKUP_DIR.glob("ledger_*.db"):
        parsed = _backup_kind_and_time(path)
        if not parsed:
            continue
        kind, stamp = parsed
        if kind == "manual":
            continue
        if stamp < cutoff:
            if _is_mobile():
                # 手机没有回收站，直接删除过期备份（数据已超过 30 天保留期）
                try:
                    path.unlink(missing_ok=True)
                    trashed.append(path.name)
                except Exception:
                    pass
                continue
            try:
                from send2trash import send2trash
                send2trash(str(path))
                trashed.append(path.name)
            except Exception:
                # 回收站不可用时保留文件，绝不永久删除
                pass
    return trashed


def backup_db(kind: str = "auto") -> str:
    if kind not in ("auto", "manual"):
        raise ValueError("备份类型不正确")
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    target = BACKUP_DIR / f"ledger_{kind}_{stamp}.db"
    src = get_conn()
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    if kind == "auto":
        cleanup_old_backups()
    return str(target)


def _backup_metadata(path: Path) -> dict:
    parsed = _backup_kind_and_time(path)
    kind, stamp = parsed if parsed else ("unknown", datetime.fromtimestamp(path.stat().st_mtime))
    item = {
        "filename": path.name,
        "kind": kind,
        "created_at": stamp.strftime("%Y-%m-%d %H:%M:%S"),
        "size": path.stat().st_size,
        "valid": False,
        "counts": {"gifts": 0, "events": 0, "households": 0},
        "error": "",
    }
    try:
        uri = "file:" + quote(str(path.resolve())) + "?mode=ro&immutable=1"
        conn = sqlite3.connect(uri, uri=True)
        check = conn.execute("PRAGMA integrity_check").fetchone()[0]
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        required = {"households", "events", "gifts"}
        if check != "ok" or not required.issubset(tables):
            item["error"] = "备份文件不完整或已损坏"
            return item
        item["counts"] = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("gifts", "events", "households")
        }
        item["valid"] = True
    except Exception:
        item["error"] = "无法读取这个备份文件"
    finally:
        try:
            conn.close()
        except Exception:
            pass
    return item


def list_backups() -> list[dict]:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    paths = sorted(BACKUP_DIR.glob("ledger_*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    return [_backup_metadata(path) for path in paths]


def delete_manual_backup(filename: str) -> dict:
    """永久删除一份手动备份；自动备份统一按保留期清理。"""
    if Path(filename).name != filename or not filename.startswith("ledger_") or not filename.endswith(".db"):
        raise ValueError("备份文件名不正确")
    path = (BACKUP_DIR / filename).resolve()
    if path.parent != BACKUP_DIR.resolve() or not path.exists():
        raise ValueError("没有找到这个备份")
    parsed = _backup_kind_and_time(path)
    if not parsed or parsed[0] != "manual":
        raise ValueError("只能手动删除手动备份")
    metadata = _backup_metadata(path)
    path.unlink()
    return {"filename": filename, "counts": metadata["counts"]}


def restore_backup(filename: str) -> dict:
    """把备份中的业务数据恢复进当前账本；保留当前账号、密码和登录会话。"""
    if Path(filename).name != filename or not filename.startswith("ledger_") or not filename.endswith(".db"):
        raise ValueError("备份文件名不正确")
    source_path = (BACKUP_DIR / filename).resolve()
    if source_path.parent != BACKUP_DIR.resolve() or not source_path.exists():
        raise ValueError("没有找到这个备份")
    source_meta = _backup_metadata(source_path)
    if not source_meta["valid"]:
        raise ValueError(source_meta["error"] or "备份文件不可用")

    safety_path = backup_db("auto")
    conn = get_conn()
    try:
        conn.execute("ATTACH DATABASE ? AS restore_db", (str(source_path),))
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM gifts")
        conn.execute("DELETE FROM events")
        conn.execute("DELETE FROM members")
        conn.execute("DELETE FROM households")
        conn.execute("DELETE FROM import_batches")

        def copy_table(table: str, gift_table: bool = False):
            main_cols = [r["name"] for r in conn.execute(f"PRAGMA main.table_info({table})")]
            backup_cols = {r["name"] for r in conn.execute(f"PRAGMA restore_db.table_info({table})")}
            if table == "import_batches" and not backup_cols:
                return
            cols = [c for c in main_cols if c in backup_cols]
            if not cols:
                return
            exprs = []
            for col in cols:
                if gift_table and col == "recorded_by":
                    exprs.append(
                        "CASE WHEN EXISTS (SELECT 1 FROM main.users u "
                        "WHERE u.id=restore_db.gifts.recorded_by) "
                        "THEN restore_db.gifts.recorded_by ELSE NULL END"
                    )
                else:
                    exprs.append(col)
            names = ",".join(cols)
            conn.execute(
                f"INSERT INTO main.{table} ({names}) "
                f"SELECT {','.join(exprs)} FROM restore_db.{table}"
            )

        for table in ("households", "members", "events"):
            copy_table(table)
        copy_table("gifts", gift_table=True)
        if source_meta["valid"]:
            copy_table("import_batches")
        conn.commit()
        conn.execute("DETACH DATABASE restore_db")
    except Exception:
        conn.rollback()
        try:
            conn.execute("DETACH DATABASE restore_db")
        except Exception:
            pass
        raise
    finally:
        conn.close()
    restored_backup = backup_db("auto")
    return {
        "safety_backup": Path(safety_path).name,
        "restored_backup": Path(restored_backup).name,
        "restored": source_meta["counts"],
        "source": filename,
    }


def import_batch_by_fingerprint(fingerprint: str) -> dict | None:
    """按业务内容指纹查询此前是否执行过同一批导入。"""
    if not fingerprint:
        return None
    with get_conn() as conn:
        row = conn.execute(
            "SELECT fingerprint,filename,gift_count,imported_at FROM import_batches WHERE fingerprint=?",
            (fingerprint,),
        ).fetchone()
        return row_to_dict(row) if row else None


def record_import_batch(fingerprint: str, filename: str, gift_count: int) -> None:
    if not fingerprint or gift_count <= 0:
        return
    with transaction() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO import_batches (fingerprint,filename,gift_count,imported_at) "
            "VALUES (?,?,?,?)",
            (fingerprint, filename or "", gift_count, now_str()),
        )


def normalize_imported_event_titles() -> dict:
    """一次性整理旧版导出恢复造成的重复“赴某家·”前缀，修改前自动备份。"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT e.id,e.title,e.event_date,e.source, "
            "(SELECT h.name FROM gifts g JOIN households h ON h.id=g.household_id "
            " WHERE g.event_id=e.id ORDER BY g.id LIMIT 1) AS household_name "
            "FROM events e WHERE e.title LIKE '赴%'"
        ).fetchall()
    changes = []
    for row in rows:
        owner = row["household_name"] or ""
        normalized = outgoing_event_title(owner, row["title"]) if owner else row["title"]
        if not owner:
            normalized = normalize_outgoing_title(row["title"])
        source = row["source"]
        if owner and source and source.startswith("xls:out|"):
            source = f"xls:out|{owner}|{event_occasion(row['title'])}|{row['event_date'] or ''}"
        if normalized != row["title"] or source != row["source"]:
            changes.append((normalized, source, row["id"]))
    if not changes:
        return {"updated": 0, "backup": None}
    backup_path = backup_db()
    with transaction() as conn:
        conn.executemany("UPDATE events SET title=?,source=? WHERE id=?", changes)
    return {"updated": len(changes), "backup": backup_path}


def clear_all_data() -> dict:
    """清空所有业务数据，重置账号为 admin/123456 并让自增 ID 从 1 重新开始。
    调用方需自行先备份（backup_db）。返回删除统计。"""
    with transaction() as conn:
        counts = {
            "gifts": conn.execute("SELECT COUNT(*) AS n FROM gifts").fetchone()["n"],
            "events": conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"],
            "members": conn.execute("SELECT COUNT(*) AS n FROM members").fetchone()["n"],
            "households": conn.execute("SELECT COUNT(*) AS n FROM households").fetchone()["n"],
        }
        # 按外键依赖顺序删除：礼金 -> 事件 -> 成员 -> 户
        conn.execute("DELETE FROM gifts")
        conn.execute("DELETE FROM events")
        conn.execute("DELETE FROM members")
        conn.execute("DELETE FROM households")
        conn.execute("DELETE FROM import_batches")
        # 账号重置为默认 admin/123456
        conn.execute("DELETE FROM users")
        conn.execute(
            "INSERT INTO users (username,password_hash,display_name,created_at) VALUES (?,?,?,?)",
            ("admin", hash_password("123456"), "管理员", now_str()),
        )
        # 清掉所有会话，强制所有人重新登录
        conn.execute("DELETE FROM sessions")
        # 自增 ID 归零：清空 sqlite_sequence（WAL 下重建表编号仍连续）
        conn.execute("DELETE FROM sqlite_sequence")
    return counts

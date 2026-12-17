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
    with get_conn() as conn:
        row = conn.execute(
            "SELECT u.id,u.username,u.display_name FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=?",
            (token,),
        ).fetchone()
        return row_to_dict(row) if row else None


def delete_session(token: str | None) -> None:
    if not token:
        return
    with transaction() as conn:
        conn.execute("DELETE FROM sessions WHERE token=?", (token,))


def verify_login(username: str, password: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if row and verify_password(password, row["password_hash"]):
            return {"id": row["id"], "username": row["username"], "display_name": row["display_name"]}
        return None


def change_password(user_id: int, old: str, new: str) -> bool:
    with transaction() as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id=?", (user_id,)).fetchone()
        if not row or not verify_password(old, row["password_hash"]):
            return False
        conn.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(new), user_id))
        return True


BACKUP_RETENTION_DAYS = 30


def cleanup_old_backups(retention_days: int = BACKUP_RETENTION_DAYS) -> list[str]:
    """把超过保留期的备份移到系统回收站，返回被清理的文件名列表。"""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    cutoff = datetime.now() - timedelta(days=retention_days)
    trashed = []
    for path in BACKUP_DIR.glob("ledger_*.db"):
        try:
            stamp = datetime.strptime(path.stem[len("ledger_"):], "%Y%m%d_%H%M%S")
        except ValueError:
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


def backup_db() -> str:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = BACKUP_DIR / f"ledger_{stamp}.db"
    src = get_conn()
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    cleanup_old_backups()
    return str(target)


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

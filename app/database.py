"""SQLite 数据库层：schema 初始化与线程安全访问。

MVP 说明：baseline 里写的是 PostgreSQL + TimescaleDB，这里在「本地可安装桌面应用」场景下
改用 SQLite（标准库、零部署、单文件），指标量级（个人健康数据）完全够用；后续要多人/多机构
部署时再平滑替换为 PostgreSQL（表结构一致，仅换驱动）。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    gender TEXT,
    birth_date TEXT,
    height_cm REAL,
    weight_kg REAL,
    blood_type TEXT,
    medical_history TEXT,
    allergies TEXT,
    current_medications TEXT,
    phone TEXT,
    address TEXT,
    emergency_contacts TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS guardians (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT,
    phone TEXT,
    relation TEXT,
    is_primary INTEGER DEFAULT 0,
    notify_channels TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS doctors (
    id TEXT PRIMARY KEY,
    name TEXT,
    hospital TEXT,
    specialty TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS devices (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    vendor TEXT,
    model TEXT,
    device_external_id TEXT,
    bound_at TEXT,
    last_sync_at TEXT,
    status TEXT
);
CREATE TABLE IF NOT EXISTS metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    device_id TEXT,
    type TEXT NOT NULL,
    value REAL NOT NULL,
    unit TEXT,
    measured_at TEXT NOT NULL,
    source TEXT NOT NULL,
    quality TEXT DEFAULT 'valid'
);
CREATE INDEX IF NOT EXISTS idx_metrics_user_time ON metrics(user_id, measured_at);
CREATE INDEX IF NOT EXISTS idx_metrics_user_type ON metrics(user_id, type);

CREATE TABLE IF NOT EXISTS symptom_sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    started_at TEXT,
    ended_at TEXT,
    transcript TEXT,
    triage_level TEXT,
    extracted TEXT,
    advice TEXT,
    notified INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS alerts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    type TEXT,
    severity TEXT,
    title TEXT,
    message TEXT,
    status TEXT DEFAULT 'pending',
    created_at TEXT,
    acknowledged_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_alerts_user ON alerts(user_id, created_at);

CREATE TABLE IF NOT EXISTS reminders (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    kind TEXT,
    title TEXT,
    detail TEXT,
    cron TEXT,
    enabled INTEGER DEFAULT 1,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS adherence_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reminder_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    taken INTEGER DEFAULT 0,
    taken_at TEXT,
    note TEXT
);
CREATE TABLE IF NOT EXISTS reports (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    type TEXT,
    period_start TEXT,
    period_end TEXT,
    summary TEXT,
    anomalies TEXT,
    advice TEXT,
    generated_at TEXT
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);

-- ===== 账号体系 =====
CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    role TEXT NOT NULL,
    display_name TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    role TEXT NOT NULL,
    created_at TEXT,
    expires_at TEXT
);
CREATE TABLE IF NOT EXISTS bindings (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    role TEXT NOT NULL,
    created_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_bindings_unique ON bindings(account_id, user_id);

-- ===== 医嘱（医生开具） =====
CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    doctor_id TEXT,
    title TEXT,
    medication TEXT,
    dosage TEXT,
    frequency TEXT,
    duration_days INTEGER,
    instructions TEXT,
    status TEXT DEFAULT 'active',
    created_at TEXT,
    stopped_at TEXT
);

-- ===== 产品功能扩展 =====
CREATE TABLE IF NOT EXISTS care_tasks (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    title TEXT,
    detail TEXT,
    assignee TEXT,
    status TEXT DEFAULT 'todo',
    due_date TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS consultations (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    account_id TEXT,
    doctor_account_id TEXT,
    subject TEXT,
    status TEXT DEFAULT 'pending',
    created_at TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS consultation_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    consultation_id TEXT NOT NULL,
    role TEXT,
    text TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS followups (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    doctor_account_id TEXT,
    title TEXT,
    plan TEXT,
    next_date TEXT,
    status TEXT DEFAULT 'active',
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS signings (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    doctor_account_id TEXT,
    status TEXT DEFAULT 'active',
    signed_at TEXT
);
CREATE TABLE IF NOT EXISTS plan_applications (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    plan_id TEXT,
    applied_at TEXT
);
CREATE TABLE IF NOT EXISTS assessments (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    type TEXT,
    score INTEGER,
    level TEXT,
    advice TEXT,
    created_at TEXT
);

-- ===== 长期记忆（Memory Agent） =====
-- kind: fact(稳定事实) / episode(情景事件) / observation(指标观察) / summary(周期小结) / profile(长期画像)
-- category: symptom / metric / metric_anomaly / medication / visit / fall / mood / preference / alert / report / care ...
CREATE TABLE IF NOT EXISTS memories (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    category TEXT,
    content TEXT NOT NULL,
    data TEXT,
    tags TEXT,
    importance REAL DEFAULT 0.5,
    confidence REAL DEFAULT 0.8,
    source TEXT,
    source_ref TEXT,
    occurred_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_accessed_at TEXT,
    access_count INTEGER DEFAULT 0,
    expires_at TEXT,
    status TEXT DEFAULT 'active',
    dedupe_key TEXT
);
CREATE INDEX IF NOT EXISTS idx_memories_user_time ON memories(user_id, occurred_at);
CREATE INDEX IF NOT EXISTS idx_memories_user_kind ON memories(user_id, kind, status);
CREATE INDEX IF NOT EXISTS idx_memories_user_cat ON memories(user_id, category);
CREATE UNIQUE INDEX IF NOT EXISTS idx_memories_dedupe ON memories(user_id, dedupe_key)
    WHERE dedupe_key IS NOT NULL;

CREATE TABLE IF NOT EXISTS session_summaries (
    session_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    summary TEXT,
    turns INTEGER DEFAULT 0,
    char_count INTEGER DEFAULT 0,
    created_at TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS memory_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_id TEXT,
    user_id TEXT NOT NULL,
    action TEXT,
    detail TEXT,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_memory_events_user ON memory_events(user_id, created_at);
"""

_conn: sqlite3.Connection | None = None
_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def new_id(prefix: str = "") -> str:
    return (prefix + uuid.uuid4().hex)[:36]


def get_conn() -> sqlite3.Connection:
    """返回共享连接（线程安全，由 _lock 串行化写操作）。"""
    global _conn
    if _conn is None:
        _conn = sqlite3.connect(str(config.DB_PATH), check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL;")
        _conn.execute("PRAGMA foreign_keys=ON;")
        _conn.executescript(_SCHEMA)
        _migrate(_conn)
        _conn.commit()
    return _conn


def _migrate(conn: sqlite3.Connection) -> None:
    """为已有数据库补充新增列（幂等）。"""
    def cols(table: str) -> set[str]:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}

    def add(table: str, name: str, decl: str) -> None:
        if name not in cols(table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    add("users", "account_id", "TEXT")
    add("guardians", "account_id", "TEXT")
    add("doctors", "account_id", "TEXT")
    add("reminders", "source", "TEXT")
    add("reminders", "created_by", "TEXT")
    add("devices", "device_type", "TEXT")
    # 医生端增强：病人描述/排序/病情分类、问诊图片、对话标签、问诊总结
    add("users", "description", "TEXT")
    add("users", "sort_order", "INTEGER DEFAULT 0")
    add("users", "disease_category", "TEXT")
    add("consultation_messages", "image", "TEXT")
    add("symptom_sessions", "tag", "TEXT")
    add("consultations", "summary", "TEXT")


def query(sql: str, params: tuple = ()) -> list[dict]:
    with _lock:
        cur = get_conn().execute(sql, params)
        rows = cur.fetchall()
        return [dict(r) for r in rows]


def query_one(sql: str, params: tuple = ()) -> dict | None:
    rows = query(sql, params)
    return rows[0] if rows else None


def execute(sql: str, params: tuple = ()) -> int:
    with _lock:
        cur = get_conn().execute(sql, params)
        get_conn().commit()
        return cur.lastrowid


def now() -> str:
    return _now()


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


def loads(text, default=None):
    if not text:
        return default
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return default


def use_database(path: str | Path) -> None:
    """切换数据库文件（测试 / 多实例部署用），并重建连接与 schema。"""
    global _conn
    with _lock:
        if _conn is not None:
            try:
                _conn.close()
            except sqlite3.Error:
                pass
            _conn = None
        config.DB_PATH = Path(path)
        get_conn()

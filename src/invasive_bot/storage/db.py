"""Подключение к SQLite, схема БД (SPECIFICATION.md §9), kv-хранилище."""

from __future__ import annotations

import sqlite3
from pathlib import Path

#: Схема БД: таблицы reports/sessions/kv + индексы (идемпотентная).
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS reports (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_vk_id    INTEGER NOT NULL,
    created_utc   TEXT NOT NULL,            -- ISO 8601 UTC
    created_local TEXT NOT NULL,            -- ISO 8601 локальное время
    latitude      REAL NOT NULL,
    longitude     REAL NOT NULL,
    coords_source TEXT NOT NULL,            -- 'geo' | 'text'
    comment       TEXT,
    photo_paths   TEXT NOT NULL,            -- JSON-массив относительных путей
    status        TEXT NOT NULL DEFAULT 'new'
);

CREATE TABLE IF NOT EXISTS sessions (
    user_vk_id    INTEGER PRIMARY KEY,
    state         TEXT NOT NULL,            -- 'IDLE' | 'PHOTOS' | ...
    draft_photos  TEXT NOT NULL DEFAULT '[]',
    draft_lat     REAL,
    draft_lon     REAL,
    draft_source  TEXT,
    draft_comment TEXT,
    repeat_count  INTEGER NOT NULL DEFAULT 0,
    updated_utc   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_reports_user ON reports(user_vk_id);
CREATE INDEX IF NOT EXISTS idx_reports_created ON reports(created_utc);
"""

#: Версия схемы (PRAGMA user_version).
USER_VERSION = 2

#: Миграции старых БД: (целевая версия, таблица, колонка, SQL).
#: Применяются только если user_version ниже целевой И колонки ещё нет
#: (свежая БД создаётся сразу полной схемой).
_MIGRATIONS: list[tuple[int, str, str, str]] = [
    # v2: черновик комментария в сессии (этап 2, FR-5)
    (2, "sessions", "draft_comment", "ALTER TABLE sessions ADD COLUMN draft_comment TEXT"),
]


def connect(db_path: Path) -> sqlite3.Connection:
    """Открыть соединение: родительский каталог, WAL, foreign_keys, Row, timeout=30."""
    db_path = Path(db_path)
    if str(db_path) != ":memory:":
        db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """Создать таблицы/индексы и применить миграции (идемпотентно).

    Новая БД сразу получает полную схему текущей версии; БД старой версии
    догоняется миграциями по PRAGMA user_version.
    """
    conn.executescript(SCHEMA_SQL)
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    for target_version, table, column, sql in _MIGRATIONS:
        if version >= target_version:
            continue
        columns = {
            row["name"] for row in conn.execute(f"PRAGMA table_info({table})")
        }
        if column not in columns:
            conn.execute(sql)
        version = target_version
    conn.execute(f"PRAGMA user_version = {USER_VERSION}")
    conn.commit()


def get_kv(conn: sqlite3.Connection, key: str) -> str | None:
    """Значение по ключу из kv или None, если ключа нет."""
    row = conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
    return None if row is None else str(row["value"])


def set_kv(conn: sqlite3.Connection, key: str, value: str) -> None:
    """Вставить или перезаписать значение по ключу (UPSERT)."""
    conn.execute(
        """
        INSERT INTO kv (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )
    conn.commit()

"""Тесты storage: db (connect/init_db/kv), reports (CRUD, порядок), sessions."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from invasive_bot.models import Report, Session, State
from invasive_bot.storage import db, reports, sessions


def make_report(**overrides: Any) -> Report:
    """Отчёт с дефолтными значениями; переопределения через kwargs."""
    fields: dict[str, Any] = {
        "id": None,
        "user_vk_id": 1,
        "created_utc": "2026-12-06T09:00:00+00:00",
        "created_local": "2026-12-06T12:00:00+03:00",
        "latitude": 55.7558,
        "longitude": 37.6173,
        "coords_source": "geo",
        "comment": "Борщевик у дороги",
        "photo_paths": ["2026/12/report_000001_1.jpg"],
        "status": "new",
    }
    fields.update(overrides)
    return Report(**fields)


# ---------------------------------------------------------------- db: connect


def test_connect_pragmas_and_row_factory(cfg) -> None:
    """WAL, foreign_keys=ON, row_factory=sqlite3.Row."""
    conn = db.connect(cfg.db_path)
    assert conn.row_factory is sqlite3.Row
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"
    conn.close()


def test_connect_creates_parent_dirs(tmp_path: Path) -> None:
    """Родительский каталог БД создаётся автоматически."""
    deep = tmp_path / "data" / "nested" / "bot.db"
    conn = db.connect(deep)
    assert deep.parent.is_dir()
    conn.close()


def test_connect_memory_db() -> None:
    """:memory: тоже поддерживается: init + kv работают."""
    conn = db.connect(Path(":memory:"))
    db.init_db(conn)
    db.set_kv(conn, "k", "v")
    assert db.get_kv(conn, "k") == "v"
    conn.close()


# ------------------------------------------------------------------ db: init


def test_init_db_creates_tables_and_indexes(cfg) -> None:
    """На новой БД созданы reports/sessions/kv, оба индекса, user_version=1."""
    conn = db.connect(cfg.db_path)
    db.init_db(conn)
    names = {
        row["name"]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'index')"
        )
    }
    assert {"reports", "sessions", "kv", "idx_reports_user", "idx_reports_created"} <= names
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.USER_VERSION
    conn.close()


def test_init_db_schema_matches_spec(cfg) -> None:
    """Точное соответствие схемы §9: типы, NOT NULL, DEFAULT, pk (PRAGMA table_info)."""
    expected: dict[str, dict[str, tuple[str, int, str | None, int]]] = {
        "reports": {
            "id": ("INTEGER", 0, None, 1),
            "user_vk_id": ("INTEGER", 1, None, 0),
            "created_utc": ("TEXT", 1, None, 0),
            "created_local": ("TEXT", 1, None, 0),
            "latitude": ("REAL", 1, None, 0),
            "longitude": ("REAL", 1, None, 0),
            "coords_source": ("TEXT", 1, None, 0),
            "comment": ("TEXT", 0, None, 0),
            "photo_paths": ("TEXT", 1, None, 0),
            "status": ("TEXT", 1, "'new'", 0),
        },
        "sessions": {
            "user_vk_id": ("INTEGER", 0, None, 1),
            "state": ("TEXT", 1, None, 0),
            "draft_photos": ("TEXT", 1, "'[]'", 0),
            "draft_lat": ("REAL", 0, None, 0),
            "draft_lon": ("REAL", 0, None, 0),
            "draft_source": ("TEXT", 0, None, 0),
            "draft_comment": ("TEXT", 0, None, 0),
            "repeat_count": ("INTEGER", 1, "0", 0),
            "updated_utc": ("TEXT", 1, None, 0),
        },
        "kv": {
            "key": ("TEXT", 0, None, 1),
            "value": ("TEXT", 1, None, 0),
        },
    }
    conn = db.connect(cfg.db_path)
    db.init_db(conn)
    for table, cols in expected.items():
        actual = {
            row["name"]: (row["type"], row["notnull"], row["dflt_value"], row["pk"])
            for row in conn.execute(f"PRAGMA table_info({table})")
        }
        assert actual == cols, f"расхождение схемы в таблице {table}"
    conn.close()


def test_init_db_idempotent(cfg) -> None:
    """Повторный init_db не падает и не дублирует таблицы."""
    conn = db.connect(cfg.db_path)
    db.init_db(conn)
    db.set_kv(conn, "longpoll", "42")
    db.init_db(conn)
    db.init_db(conn)
    assert db.get_kv(conn, "longpoll") == "42"  # данные не потеряны
    tables = [
        row["name"]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        )
        if not row["name"].startswith("sqlite_")  # sqlite_sequence — служебная
    ]
    assert tables == ["kv", "reports", "sessions"]
    conn.close()


# ---------------------------------------------------------------------- kv


def test_kv_get_set_overwrite(cfg) -> None:
    """Нет ключа -> None; set -> get; перезапись не создаёт дублей."""
    conn = db.connect(cfg.db_path)
    db.init_db(conn)
    assert db.get_kv(conn, "longpoll") is None
    db.set_kv(conn, "longpoll", "100")
    assert db.get_kv(conn, "longpoll") == "100"
    db.set_kv(conn, "longpoll", "200")
    assert db.get_kv(conn, "longpoll") == "200"
    assert conn.execute("SELECT COUNT(*) AS n FROM kv").fetchone()["n"] == 1
    conn.close()


# ------------------------------------------------------------------ reports


def test_report_roundtrip_all_fields(cfg) -> None:
    """insert -> iter/recent: все поля совпадают, JSON photo_paths без ascii-экранирования."""
    conn = db.connect(cfg.db_path)
    db.init_db(conn)
    paths = ["2026/12/отчёт_1.jpg", "2026/12/отчёт_2.png"]
    original = make_report(
        photo_paths=paths,
        coords_source="text",
        comment=None,
        status="processed",
    )
    rid = reports.insert_report(conn, original)
    assert rid > 0

    # В БД лежит JSON-массив как есть (ensure_ascii=False, кириллица не экранирована)
    raw = conn.execute(
        "SELECT photo_paths FROM reports WHERE id = ?", (rid,)
    ).fetchone()["photo_paths"]
    assert raw == json.dumps(paths, ensure_ascii=False)

    # Кругосветка через iter_reports
    (loaded,) = list(reports.iter_reports(conn))
    assert loaded.id == rid
    assert loaded.user_vk_id == 1
    assert loaded.created_utc == "2026-12-06T09:00:00+00:00"
    assert loaded.created_local == "2026-12-06T12:00:00+03:00"
    assert loaded.latitude == 55.7558
    assert loaded.longitude == 37.6173
    assert loaded.coords_source == "text"
    assert loaded.comment is None
    assert loaded.photo_paths == paths
    assert loaded.status == "processed"

    # Кругосветка через recent_reports — тот же результат
    (recent,) = reports.recent_reports(conn, 1, limit=1)
    assert recent == loaded

    assert reports.count_reports(conn, 1) == 1
    assert reports.count_reports(conn, 999) == 0
    conn.close()


def test_recent_reports_order_and_limit(cfg) -> None:
    """recent_reports: limit и порядок created_utc DESC (id DESC при равенстве)."""
    conn = db.connect(cfg.db_path)
    db.init_db(conn)
    stamps = [
        "2026-12-01T10:00:00+00:00",
        "2026-12-03T10:00:00+00:00",
        "2026-12-02T10:00:00+00:00",
    ]
    for i, ts in enumerate(stamps):
        reports.insert_report(conn, make_report(user_vk_id=7, created_utc=ts, comment=str(i)))
    # дубликат самого свежего created_utc — порядок по id DESC
    reports.insert_report(
        conn, make_report(user_vk_id=7, created_utc=stamps[1], comment="dup")
    )
    # чужой пользователь не попадает в выборку
    reports.insert_report(conn, make_report(user_vk_id=8, created_utc=stamps[1]))

    top2 = reports.recent_reports(conn, 7, limit=2)
    assert [r.comment for r in top2] == ["dup", "1"]
    assert all(r.user_vk_id == 7 for r in top2)

    all4 = reports.recent_reports(conn, 7, limit=10)
    assert [r.comment for r in all4] == ["dup", "1", "2", "0"]
    assert reports.count_reports(conn, 7) == 4

    # дефолт limit=3 из контракта
    assert len(reports.recent_reports(conn, 7)) == 3

    # iter_reports: все отчёты всех пользователей, created_utc ASC, id ASC
    exported = list(reports.iter_reports(conn))
    assert len(exported) == 5
    keys = [(r.created_utc, r.id) for r in exported]
    assert keys == sorted(keys)
    conn.close()


def test_recent_reports_empty(cfg) -> None:
    """Для пользователя без отчётов — пустой список."""
    conn = db.connect(cfg.db_path)
    db.init_db(conn)
    assert reports.recent_reports(conn, 1) == []
    conn.close()


# ------------------------------------------------------------------ sessions


def test_get_session_default_no_db_write(cfg) -> None:
    """get_session без записи в БД: IDLE-сессия с дефолтами, SELECT не находит строку."""
    conn = db.connect(cfg.db_path)
    db.init_db(conn)
    s = sessions.get_session(conn, 42)
    assert s.user_vk_id == 42
    assert s.state is State.IDLE
    assert s.draft_photos == []
    assert s.draft_lat is None
    assert s.draft_lon is None
    assert s.draft_source is None
    assert s.repeat_count == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM sessions").fetchone()["n"] == 0
    conn.close()


def test_session_save_load_all_fields(cfg) -> None:
    """save_session -> get_session: все поля сохраняются."""
    conn = db.connect(cfg.db_path)
    db.init_db(conn)
    s = sessions.get_session(conn, 42)
    s.state = State.COMMENT
    s.draft_photos = ["drafts/draft_42_1.jpg", "drafts/draft_42_2.png"]
    s.draft_lat = 59.93
    s.draft_lon = 30.33
    s.draft_source = "text"
    s.draft_comment = "заросль за гаражами"
    s.repeat_count = 3
    sessions.save_session(conn, s)

    loaded = sessions.get_session(conn, 42)
    assert loaded == s

    row = conn.execute(
        "SELECT state, updated_utc FROM sessions WHERE user_vk_id = 42"
    ).fetchone()
    assert row["state"] == "COMMENT"
    # updated_utc — валидный ISO 8601 именно UTC (офсет 0) и свежий
    updated = datetime.fromisoformat(row["updated_utc"])
    assert updated.tzinfo is not None
    assert updated.utcoffset() == timedelta(0)
    assert abs(datetime.now(timezone.utc) - updated) < timedelta(minutes=1)
    conn.close()


def test_update_photo_paths(cfg) -> None:
    """update_photo_paths: перезаписывает JSON-массив путей у существующего отчёта."""
    conn = db.connect(cfg.db_path)
    db.init_db(conn)
    rid = reports.insert_report(conn, make_report(photo_paths=[]))
    new_paths = ["2026/12/report_9_1.jpg", "2026/12/report_9_2.png"]
    reports.update_photo_paths(conn, rid, new_paths)
    loaded = reports.recent_reports(conn, 1, limit=1)[0]
    assert loaded.id == rid
    assert loaded.photo_paths == new_paths
    conn.close()


def test_session_upsert_no_duplicates(cfg) -> None:
    """Повторный save_session обновляет, а не добавляет строку."""
    conn = db.connect(cfg.db_path)
    db.init_db(conn)
    s = sessions.get_session(conn, 42)
    s.repeat_count = 1
    sessions.save_session(conn, s)
    s.repeat_count = 2
    s.draft_photos = []
    s.state = State.LOCATION
    sessions.save_session(conn, s)
    assert conn.execute("SELECT COUNT(*) AS n FROM sessions").fetchone()["n"] == 1

    other = Session(user_vk_id=777, state=State.PHOTOS)
    sessions.save_session(conn, other)
    ids = [r["user_vk_id"] for r in conn.execute("SELECT user_vk_id FROM sessions")]
    assert sorted(ids) == [42, 777]
    assert sessions.get_session(conn, 42).repeat_count == 2
    conn.close()


def test_session_delete(cfg) -> None:
    """delete_session: после удаления get_session снова возвращает дефолт."""
    conn = db.connect(cfg.db_path)
    db.init_db(conn)
    s = sessions.get_session(conn, 42)
    s.state = State.CONFIRM
    s.repeat_count = 9
    sessions.save_session(conn, s)
    sessions.delete_session(conn, 42)

    again = sessions.get_session(conn, 42)
    assert again.state is State.IDLE
    assert again.draft_photos == []
    assert again.repeat_count == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM sessions").fetchone()["n"] == 0

    # удаление несуществующей сессии — не ошибка
    sessions.delete_session(conn, 100500)
    conn.close()

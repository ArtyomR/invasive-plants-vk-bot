"""CRUD сессий диалога FSM (таблица sessions)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

from invasive_bot.models import Session, State


def _now_utc_iso() -> str:
    """Текущее время UTC в ISO 8601."""
    return datetime.now(timezone.utc).isoformat()


def _from_row(row: sqlite3.Row) -> Session:
    """Собрать Session из строки БД (draft_photos: JSON -> list[str])."""
    return Session(
        user_vk_id=int(row["user_vk_id"]),
        state=State(str(row["state"])),
        draft_photos=json.loads(str(row["draft_photos"])),
        draft_lat=row["draft_lat"],
        draft_lon=row["draft_lon"],
        draft_source=row["draft_source"],
        draft_comment=row["draft_comment"],
        repeat_count=int(row["repeat_count"]),
    )


def get_session(conn: sqlite3.Connection, user_vk_id: int) -> Session:
    """Сессия пользователя; если записи нет — IDLE-сессия с дефолтами (в БД не пишет)."""
    row = conn.execute(
        "SELECT * FROM sessions WHERE user_vk_id = ?", (user_vk_id,)
    ).fetchone()
    if row is None:
        return Session(user_vk_id=user_vk_id)
    return _from_row(row)


def save_session(conn: sqlite3.Connection, session: Session) -> None:
    """Сохранить сессию (UPSERT); updated_utc = текущее время UTC ISO 8601."""
    conn.execute(
        """
        INSERT INTO sessions
            (user_vk_id, state, draft_photos, draft_lat, draft_lon,
             draft_source, draft_comment, repeat_count, updated_utc)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_vk_id) DO UPDATE SET
            state = excluded.state,
            draft_photos = excluded.draft_photos,
            draft_lat = excluded.draft_lat,
            draft_lon = excluded.draft_lon,
            draft_source = excluded.draft_source,
            draft_comment = excluded.draft_comment,
            repeat_count = excluded.repeat_count,
            updated_utc = excluded.updated_utc
        """,
        (
            session.user_vk_id,
            session.state.value,
            json.dumps(session.draft_photos, ensure_ascii=False),
            session.draft_lat,
            session.draft_lon,
            session.draft_source,
            session.draft_comment,
            session.repeat_count,
            _now_utc_iso(),
        ),
    )
    conn.commit()


def delete_session(conn: sqlite3.Connection, user_vk_id: int) -> None:
    """Удалить сессию пользователя (отсутствие записи — не ошибка)."""
    conn.execute("DELETE FROM sessions WHERE user_vk_id = ?", (user_vk_id,))
    conn.commit()

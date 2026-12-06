"""CRUD отчётов (таблица reports)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator

from invasive_bot.models import Report


def _from_row(row: sqlite3.Row) -> Report:
    """Собрать Report из строки БД (photo_paths: JSON -> list[str])."""
    return Report(
        id=int(row["id"]),
        user_vk_id=int(row["user_vk_id"]),
        created_utc=str(row["created_utc"]),
        created_local=str(row["created_local"]),
        latitude=float(row["latitude"]),
        longitude=float(row["longitude"]),
        coords_source=str(row["coords_source"]),
        comment=row["comment"],
        photo_paths=json.loads(str(row["photo_paths"])),
        status=str(row["status"]),
    )


def insert_report(conn: sqlite3.Connection, report: Report) -> int:
    """Сохранить отчёт (photo_paths -> JSON, ensure_ascii=False); вернуть id."""
    cur = conn.execute(
        """
        INSERT INTO reports
            (user_vk_id, created_utc, created_local, latitude, longitude,
             coords_source, comment, photo_paths, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            report.user_vk_id,
            report.created_utc,
            report.created_local,
            report.latitude,
            report.longitude,
            report.coords_source,
            report.comment,
            json.dumps(report.photo_paths, ensure_ascii=False),
            report.status,
        ),
    )
    conn.commit()
    return int(cur.lastrowid)


def update_photo_paths(
    conn: sqlite3.Connection, report_id: int, photo_paths: list[str]
) -> None:
    """Обновить photo_paths отчёта (JSON, ensure_ascii=False).

    Нужен после finalize_drafts: имена постоянных файлов зависят от id,
    который известен только после insert_report.
    """
    conn.execute(
        "UPDATE reports SET photo_paths = ? WHERE id = ?",
        (json.dumps(photo_paths, ensure_ascii=False), report_id),
    )
    conn.commit()


def count_reports(conn: sqlite3.Connection, user_vk_id: int) -> int:
    """Число отчётов пользователя."""
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM reports WHERE user_vk_id = ?", (user_vk_id,)
    ).fetchone()
    return int(row["n"])


def recent_reports(
    conn: sqlite3.Connection, user_vk_id: int, limit: int = 3
) -> list[Report]:
    """Последние отчёты пользователя: created_utc DESC, при равенстве id DESC."""
    rows = conn.execute(
        """
        SELECT * FROM reports
        WHERE user_vk_id = ?
        ORDER BY created_utc DESC, id DESC
        LIMIT ?
        """,
        (user_vk_id, limit),
    ).fetchall()
    return [_from_row(row) for row in rows]


def iter_reports(conn: sqlite3.Connection) -> Iterator[Report]:
    """Все отчёты по возрастанию: created_utc ASC, id ASC (для экспорта)."""
    for row in conn.execute("SELECT * FROM reports ORDER BY created_utc ASC, id ASC"):
        yield _from_row(row)

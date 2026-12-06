"""Тесты CSV-экспорта: BOM, заголовок, порядок, экранирование, координаты."""

from __future__ import annotations

import csv
from pathlib import Path

from invasive_bot.export import DELIMITER, HEADER, PHOTO_SEP, export_csv
from invasive_bot.models import Report
from invasive_bot.storage import db, reports


def _make_report(**overrides) -> Report:
    """Отчёт с дефолтами; переопределения через kwargs."""
    fields = {
        "id": None,
        "user_vk_id": 1,
        "created_utc": "2026-12-01T10:00:00+00:00",
        "created_local": "2026-12-01T13:00:00+03:00",
        "latitude": 55.7558,
        "longitude": 37.6173,
        "coords_source": "geo",
        "comment": "борщевик; заросль, 20 кв.м",
        "photo_paths": ["2026/12/report_1_1.jpg", "2026/12/report_1_2.png"],
        "status": "new",
    }
    fields.update(overrides)
    return Report(**fields)


def test_export_bom_and_header(cfg) -> None:
    """Файл начинается с BOM utf-8-sig, первая строка — HEADER."""
    conn = db.connect(cfg.db_path)
    db.init_db(conn)
    out = export_csv(conn, cfg.db_path.parent / "exports" / "out.csv")
    raw = out.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    with open(out, encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f, delimiter=DELIMITER)
        assert next(reader) == HEADER
    conn.close()


def test_export_rows_order_and_formatting(cfg) -> None:
    """Строки по возрастанию даты; координаты 6 знаков; фото через PHOTO_SEP."""
    conn = db.connect(cfg.db_path)
    db.init_db(conn)
    reports.insert_report(
        conn, _make_report(created_utc="2026-12-03T10:00:00+00:00", latitude=59.93)
    )
    reports.insert_report(
        conn, _make_report(created_utc="2026-12-01T10:00:00+00:00", user_vk_id=2)
    )

    out = export_csv(conn, cfg.db_path.parent / "exports" / "out.csv")
    with open(out, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f, delimiter=DELIMITER))

    assert len(rows) == 3
    first, second = rows[1], rows[2]
    # отчёт от 1 декабря вставлен вторым (id=2, user 2), но идёт первым по дате
    assert first[0] == "2"
    assert first[1] == "2"
    assert first[2] == "2026-12-01T13:00:00+03:00"
    assert first[4] == "55.755800"
    assert first[5] == "37.617300"
    assert first[7] == "борщевик; заросль, 20 кв.м"  # csv сам экранирует ';'
    assert first[8] == PHOTO_SEP.join(["2026/12/report_1_1.jpg", "2026/12/report_1_2.png"])
    assert second[0] == "1"
    assert second[4] == "59.930000"
    conn.close()


def test_export_empty_db(cfg) -> None:
    """Пустая БД — CSV только с заголовком."""
    conn = db.connect(cfg.db_path)
    db.init_db(conn)
    out: Path = export_csv(conn, cfg.db_path.parent / "exports" / "empty.csv")
    with open(out, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f, delimiter=DELIMITER))
    assert rows == [HEADER]
    conn.close()


def test_export_none_comment_becomes_empty(cfg) -> None:
    """comment=None в CSV — пустая ячейка, не строка 'None'."""
    conn = db.connect(cfg.db_path)
    db.init_db(conn)
    reports.insert_report(conn, _make_report(comment=None))
    out = export_csv(conn, cfg.db_path.parent / "exports" / "out.csv")
    with open(out, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f, delimiter=DELIMITER))
    assert rows[1][7] == ""
    conn.close()

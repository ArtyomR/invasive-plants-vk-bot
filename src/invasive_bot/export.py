"""CSV-экспорт отчётов для администратора (спецификация §5 FR-6, §7).

CSV с BOM (utf-8-sig) и разделителем ';' — корректно открывается
в русской локали Excel; текстовые поля с ';' запятыми экранируются csv-модулем.
"""

from __future__ import annotations

import csv
from pathlib import Path
from sqlite3 import Connection

from invasive_bot.storage import reports

#: Разделитель полей CSV (русская локаль Excel).
DELIMITER = ";"
#: Разделитель путей фото внутри одной ячейки.
PHOTO_SEP = " | "

HEADER = [
    "id",
    "user_vk_id",
    "created_local",
    "created_utc",
    "latitude",
    "longitude",
    "coords_source",
    "comment",
    "photo_paths",
    "status",
]


def export_csv(conn: Connection, out_path: Path) -> Path:
    """Выгрузить все отчёты в CSV; возвращает путь к файлу.

    Строки — по возрастанию времени создания (как в iter_reports).
    """
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, delimiter=DELIMITER)
        writer.writerow(HEADER)
        for r in reports.iter_reports(conn):
            writer.writerow(
                [
                    r.id,
                    r.user_vk_id,
                    r.created_local,
                    r.created_utc,
                    f"{r.latitude:.6f}",
                    f"{r.longitude:.6f}",
                    r.coords_source,
                    r.comment if r.comment is not None else "",
                    PHOTO_SEP.join(r.photo_paths),
                    r.status,
                ]
            )
    return out_path

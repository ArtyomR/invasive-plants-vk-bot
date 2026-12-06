"""Скачивание фото ВК, проверка формата/размера, черновики и финализация отчётов.

Размеры и формат проверяются по содержимому (магические байты), не по
расширению (FR-2). В БД хранятся пути относительно photos_dir, всегда с '/'
(AGENTS.md).
"""

from __future__ import annotations

import logging
import shutil
import uuid
from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path

import requests

from invasive_bot.config import Config

logger = logging.getLogger(__name__)

#: Минимальный размер файла: меньше 10 КБ — заведомо некачественное фото (FR-2)
MIN_BYTES = 10 * 1024
#: Максимальный размер файла: 20 МБ (ограничение ВК)
MAX_BYTES = 20 * 1024 * 1024
#: Таймаут скачивания по умолчанию, с
_DOWNLOAD_TIMEOUT = 30

_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG"


class PhotoError(Exception):
    """Ошибка работы с фото; ``code`` — машиночитаемый ключ для texts.ERRORS.

    Возможные коды: ``download_failed``, ``too_small``, ``too_large``,
    ``unsupported_format``.
    """

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _magic_ext(data: bytes) -> str | None:
    """Формат по магическим байтам: 'jpg' | 'png' | None."""
    if data.startswith(_JPEG_MAGIC):
        return "jpg"
    if data.startswith(_PNG_MAGIC):
        return "png"
    return None


def validate_image_bytes(data: bytes) -> str:
    """Проверяет размер и формат данных; возвращает расширение 'jpg' | 'png'.

    Бросает PhotoError: too_small (< 10 КБ), too_large (> 20 МБ),
    unsupported_format (не JPEG/PNG по магическим байтам).
    """
    if len(data) < MIN_BYTES:
        raise PhotoError("too_small")
    if len(data) > MAX_BYTES:
        raise PhotoError("too_large")
    ext = _magic_ext(data)
    if ext is None:
        raise PhotoError("unsupported_format")
    return ext


def _default_fetch(url: str) -> bytes:
    """Скачивание по умолчанию: requests GET stream=True, лимит 20 МБ при чтении."""
    resp = requests.get(url, stream=True, timeout=_DOWNLOAD_TIMEOUT)
    resp.raise_for_status()
    chunks: list[bytes] = []
    total = 0
    for chunk in resp.iter_content(chunk_size=64 * 1024):
        total += len(chunk)
        if total > MAX_BYTES:
            raise PhotoError("too_large")
        chunks.append(chunk)
    return b"".join(chunks)


def download_photo(
    url: str,
    dest: Path,
    *,
    fetch: Callable[[str], bytes] | None = None,
    alt_urls: Sequence[str] = (),
) -> Path:
    """Скачивает фото в dest; при неудаче пробует alt_urls по порядку.

    ``fetch(url) -> bytes`` подменяется в тестах (сеть не трогаем); fetch,
    вернувший None, считается неудачей. Ошибки сети/HTTP кандидатов
    игнорируются; если не сработал ни один кандидат — PhotoError('download_failed').
    Данные, скачанные успешно, валидируются как в save_draft (размер/формат).
    """
    fetcher = fetch if fetch is not None else _default_fetch
    candidates = (url, *alt_urls)
    for i, candidate in enumerate(candidates):
        last = i == len(candidates) - 1
        try:
            data = fetcher(candidate)
        except (requests.RequestException, OSError):
            continue
        if not data:
            continue  # fetch отдал "ничего" — считаем ссылку истёкшей
        try:
            ext = validate_image_bytes(data)  # PhotoError: контент получен
        except PhotoError:
            # Протухшая ссылка может отдавать маленькую HTML-заглушку:
            # пробуем следующий кандидат; на последнем — ошибка наружу (P2, ревью 1C).
            if last:
                raise
            logger.warning("Кандидат %s не прошёл валидацию, пробуем следующий", candidate)
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        logger.info("Фото скачано: %s (%d байт)", dest, len(data))
        return dest
    raise PhotoError("download_failed")


def is_supported_image(path: Path) -> bool:
    """Проверяет файл как JPEG/PNG: Pillow open+verify; без Pillow — магические байты."""
    try:
        from PIL import Image  # noqa: PLC0415 — Pillow опционален на этапе проверки
    except ImportError:
        try:
            return _magic_ext(path.read_bytes()) is not None
        except OSError:
            return False
    try:
        with Image.open(path) as img:
            fmt = (img.format or "").upper()
            img.verify()
    except Exception:
        return False
    return fmt in {"JPEG", "PNG"}


def save_draft(cfg: Config, user_vk_id: int, idx: int, data: bytes) -> str:
    """Сохраняет черновик фото в drafts/ внутри cfg.photos_dir.

    Валидация — как в download_photo (размер/формат, PhotoError). Имя файла:
    ``draft_<user_vk_id>_<уникальный суффикс>_<idx>.<jpg|png>``. Возвращает
    путь ОТНОСИТЕЛЬНО cfg.photos_dir, всегда с '/'.
    """
    ext = validate_image_bytes(data)
    suffix = uuid.uuid4().hex[:8]
    name = f"draft_{user_vk_id}_{suffix}_{idx}.{ext}"
    drafts_dir = cfg.photos_dir / "drafts"
    drafts_dir.mkdir(parents=True, exist_ok=True)
    (drafts_dir / name).write_bytes(data)
    return f"drafts/{name}"


def finalize_drafts(
    photos_dir: Path, rel_paths: list[str], report_id: int, report_date: date
) -> list[str]:
    """Переносит черновики в '<YYYY>/<MM>/report_<report_id>_<n>.<ext>' (n с 1).

    Порядок n соответствует порядку rel_paths. Возвращает новые относительные
    пути (с '/'); исходные черновики удаляются.
    """
    year_dir = f"{report_date.year:04d}"
    month_dir = f"{report_date.month:02d}"
    dest_dir = photos_dir / year_dir / month_dir
    dest_dir.mkdir(parents=True, exist_ok=True)
    new_paths: list[str] = []
    for n, rel in enumerate(rel_paths, start=1):
        src = photos_dir / rel
        ext = src.suffix.lower() or ".jpg"
        dest = dest_dir / f"report_{report_id}_{n}{ext}"
        shutil.move(str(src), str(dest))
        new_paths.append(f"{year_dir}/{month_dir}/{dest.name}")
    return new_paths


def discard_drafts(photos_dir: Path, rel_paths: list[str]) -> None:
    """Удаляет черновики; отсутствие файла ошибкой не считается."""
    for rel in rel_paths:
        (photos_dir / rel).unlink(missing_ok=True)

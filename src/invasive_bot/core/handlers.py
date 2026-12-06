"""Обработчики шагов диалога и команд (спецификация §5 FR-1…FR-7, §6).

Никаких пользовательских строк здесь не собирается — все тексты из texts.py.
Сетевые вызовы — только через ctx.transport; работа с БД — через storage.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable
from uuid import uuid4

from invasive_bot import export, texts
from invasive_bot.config import Config
from invasive_bot.core import coords, fsm
from invasive_bot.media import photos
from invasive_bot.media.photos import PhotoError
from invasive_bot.models import Action, Report, Session, State
from invasive_bot.storage import reports, sessions
from invasive_bot.transport.base import (
    GeoPoint,
    IncomingMessage,
    PhotoAttachment,
    Transport,
    hide_keyboard,
    make_keyboard,
)

logger = logging.getLogger(__name__)

MAX_COMMENT_LEN = 200

#: Клавиатуры шагов (тексты кнопок — texts.BTN_*)
KB_PHOTOS = make_keyboard([[texts.BTN_DONE]])
KB_COMMENT = make_keyboard([[texts.BTN_SKIP]])
KB_CONFIRM = make_keyboard([[texts.BTN_CONFIRM, texts.BTN_RESTART]])


class Context:
    """Всё, что нужно обработчикам: конфиг, соединение БД, транспорт."""

    def __init__(self, cfg: Config, conn: sqlite3.Connection, transport: Transport) -> None:
        self.cfg = cfg
        self.conn = conn
        self.transport = transport
        #: Пользователи, уже уведомлённые о простое (один раз на эпизод, FR-9)
        self.downtime_notified: set[int] = set()


# ------------------------------------------------------------------ helpers


def _save(ctx: Context, session: Session) -> None:
    sessions.save_session(ctx.conn, session)


def _advance(ctx: Context, session: Session, action: Action) -> bool:
    """Переход FSM; False — недопустимый переход (состояние не меняется)."""
    new_state = fsm.transition(session.state, action)
    if new_state is None:
        return False
    session.state = new_state
    _save(ctx, session)
    return True


def _reply(ctx: Context, session: Session, text: str, keyboard: dict | None = None) -> None:
    ctx.transport.send_text(session.user_vk_id, text, keyboard)


def _hint_if_needed(session: Session) -> str:
    """Подсказка про /cancel после двух повторных инструкций подряд."""
    return texts.REPEAT_HINT if session.repeat_count >= 2 else ""


def _clear_report_draft(session: Session) -> None:
    """Очистить черновик отчёта, не трогая state — его выставляет _advance (FSM)."""
    session.draft_photos = []
    session.draft_lat = None
    session.draft_lon = None
    session.draft_source = None
    session.draft_comment = None
    session.repeat_count = 0


def _fresh_alt_urls(
    ctx: Context, msg: IncomingMessage, photo: PhotoAttachment
) -> list[str]:
    """Свежие ссылки на это фото через messages.getById (FR-9, истёкшие url)."""
    if msg.message_id is None:
        return []
    try:
        refreshed = ctx.transport.refresh_message_photos(msg.message_id)
    except Exception:  # noqa: BLE001 — сбой refresh не роняет обработку
        logger.warning("refresh_message_photos не удался", exc_info=True)
        return []
    return [
        p.url
        for p in refreshed
        if (p.owner_id, p.photo_id) == (photo.owner_id, photo.photo_id)
    ]


def _download_to_draft(
    ctx: Context, session: Session, msg: IncomingMessage, photo: PhotoAttachment
) -> str:
    """Скачать фото в drafts/, вернуть относительный путь; PhotoError наружу."""
    drafts_dir = ctx.cfg.photos_dir / "drafts"
    dest = drafts_dir / f"draft_{session.user_vk_id}_{uuid4().hex[:8]}.jpg"
    try:
        photos.download_photo(photo.url, dest)
    except PhotoError as exc:
        if exc.code != "download_failed":
            raise
        alt_urls = _fresh_alt_urls(ctx, msg, photo)
        photos.download_photo(photo.url, dest, alt_urls=alt_urls)
    head = dest.read_bytes()[:4]
    ext = "jpg" if head.startswith(b"\xff\xd8\xff") else "png"
    final = dest.with_suffix(f".{ext}")
    dest.rename(final)
    return f"drafts/{final.name}"


def _accept_photos(ctx: Context, session: Session, msg: IncomingMessage) -> None:
    """Скачать фото из сообщения в черновик и ответить сводкой (FR-2)."""
    accepted, failed, overflow = 0, 0, 0
    for photo in msg.photos:
        if len(session.draft_photos) >= ctx.cfg.max_photos:
            overflow += 1
            continue
        try:
            session.draft_photos.append(_download_to_draft(ctx, session, msg, photo))
            accepted += 1
        except PhotoError as exc:
            failed += 1
            logger.warning(
                "Фото не принято (код %s) от user %s", exc.code, session.user_vk_id
            )

    parts: list[str] = []
    if overflow:
        parts.append(texts.TOO_MANY_PHOTOS.format(max_n=ctx.cfg.max_photos))
    if accepted:
        n = len(session.draft_photos)
        if n >= ctx.cfg.max_photos:
            parts.append(texts.PHOTO_ACCEPTED_LAST.format(n=n))
        else:
            parts.append(texts.PHOTO_ACCEPTED.format(n=n, max_n=ctx.cfg.max_photos))
    if failed:
        parts.append(texts.PHOTO_FAILED_MANY.format(n=failed))

    # сначала persist, потом ответ: сбой send_text не потеряет скачанные фото (P2, ревью 2)
    _save(ctx, session)
    if parts:
        _reply(ctx, session, "\n".join(parts), KB_PHOTOS)


def _set_coords(ctx: Context, session: Session, lat: float, lon: float, source: str) -> None:
    session.draft_lat = lat
    session.draft_lon = lon
    session.draft_source = source
    _save(ctx, session)


def _geo_error_code(geo: GeoPoint) -> str | None:
    """Валидация геоточки ВК теми же правилами, что и текст (FR-4).

    Диапазоны и нулевую точку проверяем переиспользованием парсера;
    фиксированный формат исключает научную нотацию float для малых значений.
    """
    return coords.parse_coordinates(
        f"{geo.latitude:.10f}, {geo.longitude:.10f}"
    ).error_code


def _zone_gate(ctx: Context, session: Session, lat: float, lon: float, source: str) -> str:
    """Зонный контроль FR-4 для любой точки (текст и геоточка).

    Returns:
        'ok'   — точка в зоне;
        'out'  — вне зоны, но это повтор той же точки: принимаем с пометкой
                 (source получит суффикс '_out');
        'warn' — вне зоны впервые: точка сохранена как pending, отправлено
                 ZONE_WARNING, состояние не меняем — ждём повтор.
    """
    if coords.check_zone(lat, lon, ctx.cfg):
        return "ok"
    if session.draft_lat == lat and session.draft_lon == lon:
        return "out"
    _set_coords(ctx, session, lat, lon, source)
    session.repeat_count += 1
    _save(ctx, session)
    _reply(ctx, session, texts.ZONE_WARNING.format(lat=lat, lon=lon))
    return "warn"


def _send_summary(ctx: Context, session: Session) -> None:
    """Сводка для шага CONFIRM (FR-5); пометка «вне зоны» видна пользователю."""
    raw = session.draft_source or "text"
    source = (texts.SOURCE_GEO if raw.startswith("geo") else texts.SOURCE_TEXT) + (
        texts.SOURCE_OUT_MARK if raw.endswith("_out") else ""
    )
    comment = session.draft_comment or texts.NO_COMMENT
    _reply(
        ctx,
        session,
        texts.CONFIRM_SUMMARY.format(
            n_photos=len(session.draft_photos),
            lat=session.draft_lat,
            lon=session.draft_lon,
            coords_source=source,
            comment=comment,
        ),
        KB_CONFIRM,
    )


def _finalize_report(ctx: Context, session: Session) -> None:
    """«Отправить»: отчёт в БД, фото — в постоянные имена, сессия сброшена (FR-5).

    Повтор после сбоя безопасен: пропавшие черновики пропускаются
    (частично перенесённые файлы уже не в списке).
    """
    photos_dir = ctx.cfg.photos_dir
    existing = [p for p in session.draft_photos if (photos_dir / p).is_file()]
    report = Report(
        id=None,
        user_vk_id=session.user_vk_id,
        created_utc=datetime.now(timezone.utc).isoformat(),
        created_local=datetime.now().astimezone().isoformat(timespec="seconds"),
        latitude=session.draft_lat,
        longitude=session.draft_lon,
        coords_source=session.draft_source or "text",
        comment=session.draft_comment,
        photo_paths=[],
        status="new",
    )
    report_id = reports.insert_report(ctx.conn, report)
    try:
        final_paths = photos.finalize_drafts(
            photos_dir, existing, report_id, date.today()
        )
        reports.update_photo_paths(ctx.conn, report_id, final_paths)
    except Exception:
        logger.exception("Финализация отчёта %d не удалась", report_id)
        raise
    _advance(ctx, session, Action.CONFIRMED)  # CONFIRM → IDLE по таблице FSM
    sessions.delete_session(ctx.conn, session.user_vk_id)
    logger.info(
        "Отчёт %d сохранён (user %s, %d фото)",
        report_id, session.user_vk_id, len(final_paths),
    )
    _reply(ctx, session, texts.THANK_YOU.format(report_id=report_id), hide_keyboard())


# ------------------------------------------------------------------- states


def on_idle(ctx: Context, session: Session, msg: IncomingMessage, action: Action | None = None) -> None:
    """Первое сообщение: приветствие и старт сценария (FR-1)."""
    if msg.photos:
        _advance(ctx, session, Action.GOT_PHOTOS)
        _accept_photos(ctx, session, msg)
        return
    if msg.geo is not None:
        error_code = _geo_error_code(msg.geo)
        if error_code is not None:
            _reply(ctx, session, texts.ERRORS[error_code])
            return
        gate = _zone_gate(ctx, session, msg.geo.latitude, msg.geo.longitude, "geo")
        if gate == "warn":
            return
        _set_coords(
            ctx, session, msg.geo.latitude, msg.geo.longitude,
            "geo" if gate == "ok" else "geo_out",
        )
        _advance(ctx, session, Action.START)
        _reply(ctx, session, texts.GEO_SAVED_ASK_PHOTOS, KB_PHOTOS)
        return
    _advance(ctx, session, Action.START)
    _reply(ctx, session, texts.WELCOME, KB_PHOTOS)


def on_photos(ctx: Context, session: Session, msg: IncomingMessage, action: Action | None = None) -> None:
    """Шаг 1: приём 1–5 фото (FR-2)."""
    if action is not None and action != Action.DONE:
        # кнопка другого шага («Пропустить» и т.п.) — повторяем инструкцию
        _reply(ctx, session, texts.NOT_A_PHOTO, KB_PHOTOS)
        return
    if action == Action.DONE:
        if not session.draft_photos:
            _reply(ctx, session, texts.NOT_A_PHOTO, KB_PHOTOS)
            return
        session.repeat_count = 0
        _save(ctx, session)
        if session.draft_lat is not None:
            # координаты уже есть (например, геометкой из IDLE) — шаг LOCATION пропускаем
            _advance(ctx, session, Action.DONE)
            _advance(ctx, session, Action.GOT_LOCATION)
            _reply(ctx, session, texts.ASK_COMMENT, KB_COMMENT)
        else:
            _advance(ctx, session, Action.DONE)
            _reply(ctx, session, texts.ASK_LOCATION)
        return

    if msg.photos:
        _accept_photos(ctx, session, msg)
        return

    if msg.geo is not None:
        error_code = _geo_error_code(msg.geo)
        if error_code is not None:
            _reply(ctx, session, texts.ERRORS[error_code], KB_PHOTOS)
            return
        gate = _zone_gate(ctx, session, msg.geo.latitude, msg.geo.longitude, "geo")
        if gate == "warn":
            return
        _set_coords(
            ctx, session, msg.geo.latitude, msg.geo.longitude,
            "geo" if gate == "ok" else "geo_out",
        )
        _reply(ctx, session, texts.GEO_SAVED_IN_PHOTOS, KB_PHOTOS)
        return

    session.repeat_count += 1
    _save(ctx, session)
    _reply(ctx, session, texts.NOT_A_PHOTO + _hint_if_needed(session), KB_PHOTOS)


def on_location(ctx: Context, session: Session, msg: IncomingMessage, action: Action | None = None) -> None:
    """Шаг 2: координаты геометкой или текстом (FR-3, FR-4)."""
    if action is not None and action != Action.GOT_LOCATION:
        # кнопка не с этого шага — переспрашиваем
        _reply(ctx, session, texts.ASK_LOCATION)
        return

    if msg.geo is not None:
        error_code = _geo_error_code(msg.geo)
        if error_code is not None:
            session.repeat_count += 1
            _save(ctx, session)
            _reply(ctx, session, texts.ERRORS[error_code] + _hint_if_needed(session))
            return
        gate = _zone_gate(ctx, session, msg.geo.latitude, msg.geo.longitude, "geo")
        if gate == "warn":
            return
        _set_coords(
            ctx, session, msg.geo.latitude, msg.geo.longitude,
            "geo" if gate == "ok" else "geo_out",
        )
        session.repeat_count = 0
        _advance(ctx, session, Action.GOT_LOCATION)
        prefix = "" if gate == "ok" else texts.ZONE_ACCEPTED + "\n"
        _reply(ctx, session, prefix + texts.ASK_COMMENT, KB_COMMENT)
        return

    if msg.photos:
        _accept_photos(ctx, session, msg)
        _reply(ctx, session, texts.PHOTOS_ADDED_ASK_LOCATION)
        return

    result = coords.parse_coordinates(msg.text)
    if result.error_code is not None:
        session.repeat_count += 1
        _save(ctx, session)
        _reply(ctx, session, texts.ERRORS[result.error_code] + _hint_if_needed(session))
        return

    gate = _zone_gate(ctx, session, result.lat, result.lon, "text")
    if gate == "warn":
        return
    _set_coords(
        ctx, session, result.lat, result.lon,
        "text" if gate == "ok" else "text_out",
    )
    session.repeat_count = 0
    _advance(ctx, session, Action.GOT_LOCATION)
    prefix = "" if gate == "ok" else texts.ZONE_ACCEPTED + "\n"
    _reply(ctx, session, prefix + texts.ASK_COMMENT, KB_COMMENT)


def on_comment(ctx: Context, session: Session, msg: IncomingMessage, action: Action | None = None) -> None:
    """Шаг 3: необязательный комментарий (FR-3)."""
    if action == Action.SKIP:
        session.draft_comment = None
        _advance(ctx, session, Action.SKIP)
        _send_summary(ctx, session)
        return

    if action is not None:
        # кнопка не с этого шага («Готово», «Отправить») — переспрашиваем
        _reply(ctx, session, texts.ASK_COMMENT, KB_COMMENT)
        return

    if msg.photos:
        _accept_photos(ctx, session, msg)
        _reply(ctx, session, texts.PHOTOS_ADDED_ASK_COMMENT)
        return

    if msg.geo is not None:
        error_code = _geo_error_code(msg.geo)
        if error_code is not None:
            _reply(ctx, session, texts.ERRORS[error_code], KB_COMMENT)
            return
        gate = _zone_gate(ctx, session, msg.geo.latitude, msg.geo.longitude, session.draft_source or "geo")
        if gate == "warn":
            return
        _set_coords(
            ctx, session, msg.geo.latitude, msg.geo.longitude,
            (session.draft_source or "geo") if gate == "ok" else (session.draft_source or "geo") + "_out",
        )
        _reply(ctx, session, texts.GEO_UPDATED + " " + texts.PHOTOS_ADDED_ASK_COMMENT)
        return

    text = msg.text.strip()
    if text:
        if len(text) > MAX_COMMENT_LEN:
            _reply(ctx, session, texts.COMMENT_TOO_LONG, KB_COMMENT)
            return
        session.draft_comment = text
        _advance(ctx, session, Action.GOT_COMMENT)
        _send_summary(ctx, session)
        return

    # пустой ввод / кнопка не с этого шага
    _reply(ctx, session, texts.ASK_COMMENT, KB_COMMENT)


def on_confirm(ctx: Context, session: Session, msg: IncomingMessage, action: Action | None = None) -> None:
    """Шаг 4: подтверждение сводки (FR-5)."""
    if action == Action.RESTART:
        photos.discard_drafts(ctx.cfg.photos_dir, session.draft_photos)
        _advance(ctx, session, Action.RESTART)  # CONFIRM → PHOTOS
        _clear_report_draft(session)
        _save(ctx, session)
        _reply(ctx, session, texts.ASK_PHOTOS, KB_PHOTOS)
        return
    if action == Action.CONFIRMED:
        _finalize_report(ctx, session)
        return

    if msg.photos:
        _accept_photos(ctx, session, msg)
        _reply(ctx, session, texts.PHOTO_ADDED_CHECK)
        _send_summary(ctx, session)
        return

    session.repeat_count += 1
    _save(ctx, session)
    _send_summary(ctx, session)
    if session.repeat_count >= 2:
        _reply(ctx, session, texts.REPEAT_HINT.strip(), KB_CONFIRM)


# ----------------------------------------------------------------- commands


def cmd_start(ctx: Context, session: Session, msg: IncomingMessage) -> None:
    """FR-6: приветствие, старт нового диалога."""
    photos.discard_drafts(ctx.cfg.photos_dir, session.draft_photos)
    _clear_report_draft(session)
    _advance(ctx, session, Action.START)
    _reply(ctx, session, texts.WELCOME, KB_PHOTOS)


def cmd_help(ctx: Context, session: Session, msg: IncomingMessage) -> None:
    """FR-6: справка, состояние не меняется."""
    _reply(ctx, session, texts.HELP)


def cmd_cancel(ctx: Context, session: Session, msg: IncomingMessage) -> None:
    """FR-6/FR-8: отмена диалога, удаление несохранённых фото."""
    photos.discard_drafts(ctx.cfg.photos_dir, session.draft_photos)
    sessions.delete_session(ctx.conn, session.user_vk_id)
    _reply(ctx, session, texts.CANCELLED, hide_keyboard())


def _format_local(created_local: str) -> str:
    """ISO 8601 → «ДД.ММ.ГГГГ ЧЧ:ММ» (неудачный разбор — как есть)."""
    try:
        return datetime.fromisoformat(created_local).strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return created_local


def cmd_myreports(ctx: Context, session: Session, msg: IncomingMessage) -> None:
    """FR-6: число отчётов пользователя и последние 3."""
    user = session.user_vk_id
    count = reports.count_reports(ctx.conn, user)
    if count == 0:
        _reply(ctx, session, texts.NO_REPORTS)
        return
    lines = [texts.MY_REPORTS_HEADER.format(n=count)]
    lines += [
        texts.MY_REPORTS_ITEM.format(created_local=_format_local(r.created_local))
        for r in reports.recent_reports(ctx.conn, user)
    ]
    _reply(ctx, session, "\n".join(lines))


def cmd_export(ctx: Context, session: Session, msg: IncomingMessage) -> None:
    """FR-6: CSV со всеми отчётами, только для администраторов."""
    if session.user_vk_id not in ctx.cfg.admin_vk_ids:
        _reply(ctx, session, texts.ADMIN_ONLY)
        return
    out_path = (
        ctx.cfg.db_path.parent
        / "exports"
        / f"export_{datetime.now():%Y%m%d_%H%M%S}.csv"
    )
    export.export_csv(ctx.conn, out_path)
    ctx.transport.send_document(session.user_vk_id, out_path)
    _reply(
        ctx,
        session,
        texts.EXPORT_DONE.format(filename=out_path.name) + "\n" + texts.EXPORT_PRIVACY_NOTE,
    )
    logger.info("Экспорт %s отправлен админу %s", out_path.name, session.user_vk_id)


#: Известные команды (FR-6); неизвестный «/токен» трактуется как обычный текст.
COMMANDS: dict[str, Callable[[Context, Session, IncomingMessage], None]] = {
    "/start": cmd_start,
    "/help": cmd_help,
    "/cancel": cmd_cancel,
    "/myreports": cmd_myreports,
    "/export": cmd_export,
}

#: Обработчики состояний FSM (§6).
STATE_HANDLERS: dict[State, Callable[[Context, Session, IncomingMessage, Action | None], None]] = {
    State.IDLE: on_idle,
    State.PHOTOS: on_photos,
    State.LOCATION: on_location,
    State.COMMENT: on_comment,
    State.CONFIRM: on_confirm,
}

#: Метки кнопок ВК → действия FSM.
BUTTON_ACTIONS: dict[str, Action] = {
    texts.BTN_DONE.lower(): Action.DONE,
    texts.BTN_CONFIRM.lower(): Action.CONFIRMED,
    texts.BTN_RESTART.lower(): Action.RESTART,
    texts.BTN_SKIP.lower(): Action.SKIP,
}

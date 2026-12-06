"""Интеграционные тесты ядра: сквозные сценарии через FakeTransport (офлайн).

Сеть не трогается: _default_fetch подменяется на генератор изображений
(autouse-фикстура), транспорт — FakeTransport.
"""

from __future__ import annotations

import io
import random
import re
import time
from pathlib import Path

import pytest
from PIL import Image

from invasive_bot import texts
from invasive_bot.core.handlers import Context
from invasive_bot.core.router import handle_batch, handle_message
from invasive_bot.media import photos as photos_mod
from invasive_bot.models import Report, State
from invasive_bot.storage import db, reports, sessions
from invasive_bot.transport.base import GeoPoint, IncomingMessage, PhotoAttachment
from invasive_bot.transport.fake import FakeTransport

_RNG = random.Random(42)
_MID = iter(range(10_000))
_PID = iter(range(10_000))


def _noise_image(fmt: str, size: int = 256) -> bytes:
    """Настоящее изображение из шума (> 10 КБ)."""
    img = Image.new("RGB", (size, size))
    img.putdata(
        [(_RNG.randrange(256), _RNG.randrange(256), _RNG.randrange(256)) for _ in range(size * size)]
    )
    buf = io.BytesIO()
    img.save(buf, fmt)
    return buf.getvalue()


@pytest.fixture(scope="module")
def jpeg_bytes() -> bytes:
    return _noise_image("JPEG")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch, jpeg_bytes: bytes):
    """Фото «скачиваются» из генератора — сеть не используется."""
    monkeypatch.setattr(photos_mod, "_default_fetch", lambda url: jpeg_bytes)


@pytest.fixture
def ctx(cfg) -> Context:
    conn = db.connect(cfg.db_path)
    db.init_db(conn)
    return Context(cfg=cfg, conn=conn, transport=FakeTransport())


def _msg(
    text: str = "",
    photos: list[PhotoAttachment] | None = None,
    geo: GeoPoint | None = None,
    user: int = 42,
    date_utc: int | None = None,
) -> IncomingMessage:
    return IncomingMessage(
        user_vk_id=user,
        text=text,
        date_utc=date_utc if date_utc is not None else int(time.time()),
        message_id=next(_MID),
        photos=photos or [],
        geo=geo,
    )


def _photo(url: str = "u") -> PhotoAttachment:
    return PhotoAttachment(url=url, owner_id=-123, photo_id=next(_PID))


def _sent_texts(ctx: Context) -> list[str]:
    return [s.text or "" for s in ctx.transport.sent if s.kind == "text"]


def _walk_to_confirm(ctx: Context, coords_text: str = "55.7558, 37.6173") -> None:
    """Стандартный путь до шага CONFIRM: 2 фото → Готово → координаты → комментарий."""
    handle_message(ctx, _msg(photos=[_photo(), _photo()]))
    handle_message(ctx, _msg(text="Готово"))
    handle_message(ctx, _msg(text=coords_text))
    handle_message(ctx, _msg(text="заросль у дороги"))


# ------------------------------------------------------- основной сценарий


def test_full_scenario_text_coords(ctx: Context, cfg) -> None:
    """Фото → Готово → координаты текстом → комментарий → Отправить (FR-2…FR-5, §14)."""
    _walk_to_confirm(ctx)
    assert sessions.get_session(ctx.conn, 42).state is State.CONFIRM

    handle_message(ctx, _msg(text="Отправить"))

    all_texts = _sent_texts(ctx)
    assert all_texts[0].startswith("Принято фото 2 из 5")
    assert texts.ASK_LOCATION in all_texts
    assert texts.ASK_COMMENT in all_texts
    assert "55.755800" in all_texts[-2]  # сводка
    assert "Отчёт №1 сохранён" in all_texts[-1]

    # отчёт в БД и файлы на диске
    saved = reports.recent_reports(ctx.conn, 42)[0]
    assert saved.latitude == pytest.approx(55.7558)
    assert saved.coords_source == "text"
    assert saved.comment == "заросль у дороги"
    assert saved.photo_paths, "пути к фото не записаны"
    photos_dir = cfg.photos_dir
    for rel in saved.photo_paths:
        assert (photos_dir / rel).is_file(), rel
    assert saved.photo_paths[0].count("/") == 2  # YYYY/MM/name

    # сессия завершена
    assert sessions.get_session(ctx.conn, 42).state is State.IDLE


def test_geo_first_flow_skips_location(ctx: Context) -> None:
    """Геоточка из IDLE сохраняется, шаг LOCATION пропускается (FR-3)."""
    handle_message(ctx, _msg(geo=GeoPoint(latitude=59.93, longitude=30.33)))
    assert sessions.get_session(ctx.conn, 42).state is State.PHOTOS
    assert texts.GEO_SAVED_ASK_PHOTOS in _sent_texts(ctx)

    handle_message(ctx, _msg(photos=[_photo()]))
    handle_message(ctx, _msg(text="Готово"))
    assert sessions.get_session(ctx.conn, 42).state is State.COMMENT
    assert texts.ASK_COMMENT in _sent_texts(ctx)
    assert texts.ASK_LOCATION not in _sent_texts(ctx)

    handle_message(ctx, _msg(text="Пропустить"))
    handle_message(ctx, _msg(text="Отправить"))

    saved = reports.recent_reports(ctx.conn, 42)[0]
    assert saved.coords_source == "geo"
    assert saved.comment is None


# ------------------------------------------------------------- команды


def test_cancel_removes_drafts(ctx: Context, cfg) -> None:
    """/cancel: черновики удалены, сессия сброшена (FR-6, §14)."""
    handle_message(ctx, _msg(photos=[_photo()]))
    drafts_dir = cfg.photos_dir / "drafts"
    assert any(drafts_dir.iterdir())

    handle_message(ctx, _msg(text="/cancel"))

    assert texts.CANCELLED in _sent_texts(ctx)
    assert not any(drafts_dir.iterdir())
    assert sessions.get_session(ctx.conn, 42).state is State.IDLE
    assert conn_rows(ctx) == 0


def conn_rows(ctx: Context) -> int:
    row = ctx.conn.execute("SELECT COUNT(*) AS n FROM sessions").fetchone()
    return int(row["n"])


def test_start_resets_dialog(ctx: Context) -> None:
    """/start в середине сценария: черновик очищен, заново запрос фото (FR-6)."""
    handle_message(ctx, _msg(photos=[_photo()]))
    handle_message(ctx, _msg(text="/start"))
    assert texts.WELCOME in _sent_texts(ctx)
    assert sessions.get_session(ctx.conn, 42).state is State.PHOTOS


def test_myreports(ctx: Context) -> None:
    """/myreports: нет отчётов → NO_REPORTS; после сохранения — счётчик и даты."""
    handle_message(ctx, _msg(text="/myreports"))
    assert texts.NO_REPORTS in _sent_texts(ctx)

    _walk_to_confirm(ctx)
    handle_message(ctx, _msg(text="Отправить"))
    handle_message(ctx, _msg(text="/myreports"))
    last = _sent_texts(ctx)[-1]
    assert "1 отчёт" in last
    assert re.search(r"\d{2}\.\d{2}\.\d{4}", last)  # дата в формате ДД.ММ.ГГГГ


def test_export_admin_only(ctx: Context) -> None:
    """/export: админу — CSV-файл, прочим — отказ (FR-6)."""
    handle_message(ctx, _msg(text="/export", user=222))
    assert texts.ADMIN_ONLY in _sent_texts(ctx)

    handle_message(ctx, _msg(text="/export", user=111))  # админ из fixture cfg
    docs = [s for s in ctx.transport.sent if s.kind == "document"]
    assert len(docs) == 1
    assert docs[0].path.is_file()
    assert "Экспорт готов" in _sent_texts(ctx)[-1]


# ------------------------------------------------------- устойчивость (FR-8/FR-9)


def test_downtime_notice_before_handling(ctx: Context) -> None:
    """Отложенное сообщение: сначала DOWNTIME_NOTICE (FR-9, §15.8)."""
    old = int(time.time()) - 20 * 60  # старше порога 15 минут
    handle_batch(ctx, [_msg(photos=[_photo()], date_utc=old)])

    sent = _sent_texts(ctx)
    assert sent[0] == texts.DOWNTIME_NOTICE
    assert sent[1].startswith("Принято фото")


def test_fresh_message_no_downtime_notice(ctx: Context) -> None:
    """Свежее сообщение — без уведомления о простое."""
    handle_batch(ctx, [_msg(text="/help")])
    assert texts.DOWNTIME_NOTICE not in _sent_texts(ctx)


def test_handler_error_does_not_stop_batch(ctx: Context, monkeypatch) -> None:
    """Исключение в обработчике: лог + GENERIC_ERROR, цикл живёт (FR-8)."""
    from invasive_bot.core import handlers

    def boom(ctx_arg, session, msg, action=None):
        raise RuntimeError("fail")

    monkeypatch.setitem(handlers.STATE_HANDLERS, State.IDLE, boom)
    handle_batch(ctx, [_msg(text="привет")])
    assert texts.GENERIC_ERROR in _sent_texts(ctx)


# ------------------------------------------------------- координаты (FR-3/FR-4)


def test_zone_warning_then_repeat_accept(ctx: Context) -> None:
    """Точка вне зоны: предупреждение; повтор той же точки — принято с пометкой (FR-4)."""
    handle_message(ctx, _msg(photos=[_photo(), _photo()]))
    handle_message(ctx, _msg(text="Готово"))
    handle_message(ctx, _msg(text="10, 30"))
    assert texts.ZONE_WARNING.format(lat=10.0, lon=30.0) in _sent_texts(ctx)
    assert sessions.get_session(ctx.conn, 42).state is State.LOCATION

    handle_message(ctx, _msg(text="10, 30"))
    assert any(texts.ZONE_ACCEPTED in t for t in _sent_texts(ctx))
    assert sessions.get_session(ctx.conn, 42).state is State.COMMENT


def test_invalid_coords_keeps_state(ctx: Context) -> None:
    """Невалидные координаты: текст ошибки, состояние не меняется (FR-4)."""
    handle_message(ctx, _msg(photos=[_photo()]))
    handle_message(ctx, _msg(text="Готово"))
    handle_message(ctx, _msg(text="привет"))
    assert texts.ERRORS["invalid_numbers"] in _sent_texts(ctx)
    assert sessions.get_session(ctx.conn, 42).state is State.LOCATION


def test_repeat_hint_after_two_reprompts(ctx: Context) -> None:
    """После двух повторных инструкций появляется подсказка про /cancel."""
    handle_message(ctx, _msg(photos=[_photo()]))
    handle_message(ctx, _msg(text="Готово"))
    handle_message(ctx, _msg(text="привет"))
    first_error = _sent_texts(ctx)[-1]
    handle_message(ctx, _msg(text="ещё мусор"))
    second_error = _sent_texts(ctx)[-1]
    assert texts.REPEAT_HINT.strip() not in first_error
    assert texts.REPEAT_HINT.strip() in second_error


def test_geo_point_out_of_range_rejected(ctx: Context) -> None:
    """Геоточка с невалидными значениями — ошибка, не сохранение (FR-4, ревью 1B)."""
    handle_message(ctx, _msg(geo=GeoPoint(latitude=500.0, longitude=30.0)))
    assert texts.ERRORS["out_of_range"] in _sent_texts(ctx)
    assert sessions.get_session(ctx.conn, 42).draft_lat is None


# ------------------------------------------------------------- фото (FR-2)


def test_too_many_photos(ctx: Context, cfg) -> None:
    """Больше max_photos: лишние отклонены, файлы не созданы (FR-2)."""
    handle_message(ctx, _msg(photos=[_photo() for _ in range(6)]))
    assert len(sessions.get_session(ctx.conn, 42).draft_photos) == 5
    last = _sent_texts(ctx)[-1]
    assert "не больше 5" in last
    assert len(list((cfg.photos_dir / "drafts").iterdir())) == 5


def test_download_failure_with_fresh_url(ctx: Context, monkeypatch, jpeg_bytes: bytes) -> None:
    """Истёкшая ссылка: retry через refresh_message_photos (FR-9)."""
    import requests

    def failing_fetch(url: str) -> bytes:
        if url == "expired":
            raise requests.ConnectionError("gone")
        return jpeg_bytes

    monkeypatch.setattr(photos_mod, "_default_fetch", failing_fetch)
    mid = next(_MID)
    msg = IncomingMessage(
        user_vk_id=42, text="", date_utc=int(time.time()), message_id=mid,
        photos=[PhotoAttachment(url="expired", owner_id=-123, photo_id=7)],
    )
    ctx.transport.refresh_map[mid] = [
        PhotoAttachment(url="fresh", owner_id=-123, photo_id=7)
    ]
    handle_message(ctx, msg)
    assert len(sessions.get_session(ctx.conn, 42).draft_photos) == 1


def test_download_failure_without_refresh(ctx: Context, monkeypatch) -> None:
    """Все ссылки недоступны: PHOTO_FAILED_MANY, фото не принято (FR-2/FR-8)."""
    import requests

    monkeypatch.setattr(
        photos_mod, "_default_fetch", lambda url: (_ for _ in ()).throw(requests.ConnectionError())
    )
    handle_message(ctx, _msg(photos=[_photo()]))
    assert texts.PHOTO_FAILED_MANY.format(n=1) in _sent_texts(ctx)
    assert sessions.get_session(ctx.conn, 42).draft_photos == []


def test_photo_error_propagates_as_failure_reply(ctx: Context, monkeypatch) -> None:
    """Слишком маленькое содержимое: пользователь получает отказ, файл не создан."""
    monkeypatch.setattr(photos_mod, "_default_fetch", lambda url: b"<html>tiny</html>")
    handle_message(ctx, _msg(photos=[_photo()]))
    assert texts.PHOTO_FAILED_MANY.format(n=1) in _sent_texts(ctx)


# ------------------------------------------------------------ прочие шаги


def test_restart_from_confirm(ctx: Context, cfg) -> None:
    """«Начать заново» на подтверждении: черновики удалены, снова шаг фото (FR-5)."""
    _walk_to_confirm(ctx)
    handle_message(ctx, _msg(text="Начать заново"))
    assert texts.ASK_PHOTOS in _sent_texts(ctx)
    assert sessions.get_session(ctx.conn, 42).state is State.PHOTOS
    assert not any((cfg.photos_dir / "drafts").iterdir())


def test_wrong_state_button_reprompts(ctx: Context) -> None:
    """Кнопка чужого шага не выполняет действие, а переспрашивает."""
    handle_message(ctx, _msg(photos=[_photo()]))
    handle_message(ctx, _msg(text="Готово"))
    handle_message(ctx, _msg(text="Пропустить"))  # SKIP на шаге LOCATION
    assert _sent_texts(ctx)[-1] == texts.ASK_LOCATION
    assert sessions.get_session(ctx.conn, 42).state is State.LOCATION


def test_summary_shows_geo_source(ctx: Context) -> None:
    """Сводка указывает источник координат (геометка/текст)."""
    handle_message(ctx, _msg(geo=GeoPoint(latitude=59.93, longitude=30.33)))
    handle_message(ctx, _msg(photos=[_photo()]))
    handle_message(ctx, _msg(text="Готово"))
    handle_message(ctx, _msg(text="Пропустить"))
    summary = _sent_texts(ctx)[-1]
    assert texts.SOURCE_GEO in summary
    assert "59.930000" in summary


# --------------------------------------------- добор покрытия ветвей handlers


def test_first_text_message_starts_dialog(ctx: Context) -> None:
    """Первое сообщение текстом из IDLE: приветствие и переход к шагу фото (FR-1)."""
    handle_message(ctx, _msg(text="привет"))
    assert texts.WELCOME in _sent_texts(ctx)
    assert sessions.get_session(ctx.conn, 42).state is State.PHOTOS


def test_done_without_photos_reprompts(ctx: Context) -> None:
    """«Готово» без фото: повторная инструкция, состояние не меняется (FR-2)."""
    handle_message(ctx, _msg(text="привет"))  # IDLE → PHOTOS без фото
    handle_message(ctx, _msg(text="Готово"))
    assert _sent_texts(ctx)[-1] == texts.NOT_A_PHOTO
    assert sessions.get_session(ctx.conn, 42).state is State.PHOTOS


def test_text_repeat_hint_at_photos(ctx: Context) -> None:
    """Текст без фото на шаге PHOTOS: инструкция, после двух — подсказка (FR-2)."""
    handle_message(ctx, _msg(text="привет"))
    handle_message(ctx, _msg(text="раз"))
    handle_message(ctx, _msg(text="два"))
    last = _sent_texts(ctx)[-1]
    assert texts.NOT_A_PHOTO in last
    assert texts.REPEAT_HINT.strip() in last


def test_geo_at_photos_step(ctx: Context) -> None:
    """Геоточка на шаге PHOTOS: координаты сохранены; невалидная — ошибка (FR-3/FR-4)."""
    handle_message(ctx, _msg(text="привет"))
    handle_message(ctx, _msg(geo=GeoPoint(latitude=59.93, longitude=30.33)))
    assert texts.GEO_SAVED_IN_PHOTOS in _sent_texts(ctx)
    assert sessions.get_session(ctx.conn, 42).draft_lat == pytest.approx(59.93)

    handle_message(ctx, _msg(geo=GeoPoint(latitude=500.0, longitude=30.0)))
    assert texts.ERRORS["out_of_range"] in _sent_texts(ctx)


def test_geo_at_location_step(ctx: Context) -> None:
    """Геоточка на шаге LOCATION: координаты приняты, шаг комментария (FR-3)."""
    handle_message(ctx, _msg(photos=[_photo()]))
    handle_message(ctx, _msg(text="Готово"))
    handle_message(ctx, _msg(geo=GeoPoint(latitude=59.93, longitude=30.33)))
    assert texts.ASK_COMMENT in _sent_texts(ctx)
    assert sessions.get_session(ctx.conn, 42).state is State.COMMENT

    handle_message(ctx, _msg(text="Пропустить"))
    handle_message(ctx, _msg(text="Отправить"))
    assert reports.recent_reports(ctx.conn, 42)[0].coords_source == "geo"


def test_geo_invalid_at_location(ctx: Context) -> None:
    """Невалидная геоточка на шаге LOCATION: ошибка, состояние сохранено (FR-4)."""
    handle_message(ctx, _msg(photos=[_photo()]))
    handle_message(ctx, _msg(text="Готово"))
    handle_message(ctx, _msg(geo=GeoPoint(latitude=59.93, longitude=500.0)))
    assert texts.ERRORS["out_of_range"] in _sent_texts(ctx)
    assert sessions.get_session(ctx.conn, 42).state is State.LOCATION


def test_photos_at_location_step(ctx: Context, cfg) -> None:
    """Фото на шаге LOCATION: добавляются в черновик, координаты всё ещё ждём (FR-2)."""
    handle_message(ctx, _msg(photos=[_photo()]))
    handle_message(ctx, _msg(text="Готово"))
    handle_message(ctx, _msg(photos=[_photo()]))
    assert texts.PHOTOS_ADDED_ASK_LOCATION in _sent_texts(ctx)
    assert len(sessions.get_session(ctx.conn, 42).draft_photos) == 2
    assert sessions.get_session(ctx.conn, 42).state is State.LOCATION


def test_wrong_button_at_comment(ctx: Context) -> None:
    """Кнопка чужого шага на COMMENT: переспрос, действие не выполняется (§6)."""
    _walk_to_confirm(ctx)  # до комментария
    # вернёмся в COMMENT: идём заново по сценарию
    handle_message(ctx, _msg(text="Начать заново"))
    handle_message(ctx, _msg(photos=[_photo()]))
    handle_message(ctx, _msg(text="Готово"))
    handle_message(ctx, _msg(text="55.7558, 37.6173"))
    assert sessions.get_session(ctx.conn, 42).state is State.COMMENT
    handle_message(ctx, _msg(text="Отправить"))  # CONFIRMED на COMMENT
    assert _sent_texts(ctx)[-1] == texts.ASK_COMMENT
    assert sessions.get_session(ctx.conn, 42).state is State.COMMENT


def test_photos_and_geo_update_at_comment(ctx: Context) -> None:
    """Фото и геоточка на шаге COMMENT: фото в черновик, координаты обновлены (FR-2/FR-3)."""
    handle_message(ctx, _msg(photos=[_photo()]))
    handle_message(ctx, _msg(text="Готово"))
    handle_message(ctx, _msg(text="55.7558, 37.6173"))
    handle_message(ctx, _msg(photos=[_photo()]))
    assert texts.PHOTOS_ADDED_ASK_COMMENT in _sent_texts(ctx)

    handle_message(ctx, _msg(geo=GeoPoint(latitude=59.93, longitude=30.33)))
    assert any(texts.GEO_UPDATED in t for t in _sent_texts(ctx))
    s = sessions.get_session(ctx.conn, 42)
    assert s.draft_lat == pytest.approx(59.93)
    assert s.state is State.COMMENT


def test_comment_too_long_rejected(ctx: Context) -> None:
    """Комментарий длиннее 200 символов: отказ, остаёмся на шаге (FR-3)."""
    handle_message(ctx, _msg(photos=[_photo()]))
    handle_message(ctx, _msg(text="Готово"))
    handle_message(ctx, _msg(text="55.7558, 37.6173"))
    handle_message(ctx, _msg(text="ж" * 201))
    assert _sent_texts(ctx)[-1] == texts.COMMENT_TOO_LONG
    assert sessions.get_session(ctx.conn, 42).state is State.COMMENT


def test_empty_message_at_comment_reprompts(ctx: Context) -> None:
    """Пустое сообщение (стикер и т.п.) на COMMENT: повторный запрос комментария."""
    handle_message(ctx, _msg(photos=[_photo()]))
    handle_message(ctx, _msg(text="Готово"))
    handle_message(ctx, _msg(text="55.7558, 37.6173"))
    handle_message(ctx, _msg(text=""))
    assert _sent_texts(ctx)[-1] == texts.ASK_COMMENT


def test_photos_and_repeat_at_confirm(ctx: Context) -> None:
    """Фото на CONFIRM обновляют сводку; неясный текст — сводка и подсказка (FR-5)."""
    _walk_to_confirm(ctx)
    handle_message(ctx, _msg(photos=[_photo()]))
    assert texts.PHOTO_ADDED_CHECK in _sent_texts(ctx)
    assert "Проверьте данные" in _sent_texts(ctx)[-1]

    handle_message(ctx, _msg(text="что-то непонятное"))
    assert "Проверьте данные" in _sent_texts(ctx)[-1]
    handle_message(ctx, _msg(text="ещё раз непонятно"))
    assert any(texts.REPEAT_HINT.strip() in t for t in _sent_texts(ctx)[-2:])
    assert sessions.get_session(ctx.conn, 42).state is State.CONFIRM


def test_refresh_raises_falls_back_to_failure(ctx: Context, monkeypatch) -> None:
    """Сбой refresh_message_photos: обработка не падает, отказ по фото (FR-9)."""
    import requests

    monkeypatch.setattr(
        photos_mod, "_default_fetch", lambda url: (_ for _ in ()).throw(requests.ConnectionError())
    )
    ctx.transport.refresh_message_photos = lambda mid: (_ for _ in ()).throw(
        RuntimeError("api down")
    )
    handle_message(ctx, _msg(photos=[_photo()]))
    assert texts.PHOTO_FAILED_MANY.format(n=1) in _sent_texts(ctx)
    assert sessions.get_session(ctx.conn, 42).draft_photos == []


def test_message_without_id_download_failure(ctx: Context, monkeypatch) -> None:
    """Сообщение без message_id: refresh недоступен — обычный отказ по фото (FR-9)."""
    import requests

    monkeypatch.setattr(
        photos_mod, "_default_fetch", lambda url: (_ for _ in ()).throw(requests.ConnectionError())
    )
    msg = IncomingMessage(
        user_vk_id=42, text="", date_utc=int(time.time()), message_id=None,
        photos=[_photo()],
    )
    handle_message(ctx, msg)
    assert texts.PHOTO_FAILED_MANY.format(n=1) in _sent_texts(ctx)


def test_format_local_fallback() -> None:
    """Не-ISO строка в created_local возвращается как есть (§5 FR-6)."""
    from invasive_bot.core.handlers import _format_local

    assert _format_local("2026-12-06T12:00:00+03:00") == "06.12.2026 12:00"
    assert _format_local("мусор") == "мусор"


# --------------------------------- находки ревью этапа 2: зоны у гео, пометки


def test_geo_out_of_zone_at_location_repeat_accept(ctx: Context) -> None:
    """Геоточка вне зоны: предупреждение; повтор — принята с пометкой geo_out (FR-4, P1/P2)."""
    handle_message(ctx, _msg(photos=[_photo()]))
    handle_message(ctx, _msg(text="Готово"))
    handle_message(ctx, _msg(geo=GeoPoint(latitude=10.0, longitude=30.0)))
    assert texts.ZONE_WARNING.format(lat=10.0, lon=30.0) in _sent_texts(ctx)
    assert sessions.get_session(ctx.conn, 42).state is State.LOCATION

    handle_message(ctx, _msg(geo=GeoPoint(latitude=10.0, longitude=30.0)))
    assert sessions.get_session(ctx.conn, 42).draft_source == "geo_out"
    assert sessions.get_session(ctx.conn, 42).state is State.COMMENT

    handle_message(ctx, _msg(text="Пропустить"))
    summary = _sent_texts(ctx)[-1]
    assert texts.SOURCE_OUT_MARK in summary  # пометка видна в сводке

    handle_message(ctx, _msg(text="Отправить"))
    assert reports.recent_reports(ctx.conn, 42)[0].coords_source == "geo_out"


def test_geo_out_of_zone_at_idle_warns(ctx: Context) -> None:
    """Геоточка вне зоны из IDLE: предупреждение, сценарий не стартует (FR-4, P1)."""
    handle_message(ctx, _msg(geo=GeoPoint(latitude=10.0, longitude=30.0)))
    assert texts.ZONE_WARNING.format(lat=10.0, lon=30.0) in _sent_texts(ctx)
    assert sessions.get_session(ctx.conn, 42).state is State.IDLE

    handle_message(ctx, _msg(geo=GeoPoint(latitude=10.0, longitude=30.0)))
    assert texts.GEO_SAVED_ASK_PHOTOS in _sent_texts(ctx)
    assert sessions.get_session(ctx.conn, 42).draft_source == "geo_out"
    assert sessions.get_session(ctx.conn, 42).state is State.PHOTOS


def test_text_out_marker_persisted(ctx: Context) -> None:
    """Текстовая точка вне зоны по повтору сохраняется как text_out (P2)."""
    handle_message(ctx, _msg(photos=[_photo()]))
    handle_message(ctx, _msg(text="Готово"))
    handle_message(ctx, _msg(text="10, 30"))
    handle_message(ctx, _msg(text="10, 30"))
    handle_message(ctx, _msg(text="Пропустить"))
    handle_message(ctx, _msg(text="Отправить"))
    assert reports.recent_reports(ctx.conn, 42)[0].coords_source == "text_out"


def test_downtime_notice_once_per_user(ctx: Context) -> None:
    """Два старых сообщения одного пользователя — одно уведомление (P3, ревью 2)."""
    old = int(time.time()) - 20 * 60
    handle_batch(ctx, [_msg(text="раз", date_utc=old), _msg(text="два", date_utc=old)])
    notices = [t for t in _sent_texts(ctx) if t == texts.DOWNTIME_NOTICE]
    assert len(notices) == 1


def test_session_survives_new_context(cfg) -> None:
    """Перезапуск бота (новый Context на той же БД) не теряет диалог (§14, FR-8)."""
    conn = db.connect(cfg.db_path)
    db.init_db(conn)
    ctx1 = Context(cfg=cfg, conn=conn, transport=FakeTransport())
    handle_message(ctx1, _msg(photos=[_photo()]))

    # «перезапуск»: новый транспорт, та же БД
    ctx2 = Context(cfg=cfg, conn=conn, transport=FakeTransport())
    assert sessions.get_session(ctx2.conn, 42).state is State.PHOTOS
    handle_message(ctx2, _msg(text="Готово"))
    assert sessions.get_session(ctx2.conn, 42).state is State.LOCATION


def test_notify_admins_history_lost(ctx: Context) -> None:
    """Алерт админам при failed=1: доставляется, сбой не роняет (FR-9)."""
    from invasive_bot.main import notify_admins_history_lost

    notify_admins_history_lost(ctx)
    alerts = [s for s in ctx.transport.sent if s.user_vk_id == 111]
    assert len(alerts) == 1
    assert "failed=1" in alerts[0].text

    ctx.transport.raise_on_send = RuntimeError("vk down")
    notify_admins_history_lost(ctx)  # не падает
    ctx.transport.raise_on_send = None

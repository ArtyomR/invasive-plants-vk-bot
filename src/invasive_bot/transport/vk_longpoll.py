"""Транспорт ВК: Bots Long Poll, отправка сообщений/документов, разбор событий.

Единственное место проекта с сетевым кодом ВК (AGENTS.md). Курсор Long Poll
(server/key/ts) хранится одной JSON-записью в kv-хранилище под ключом
``longpoll`` через колбэки ``kv_get``/``kv_set`` (FR-9).
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Callable
from pathlib import Path

import requests
import vk_api

from invasive_bot.config import Config
from invasive_bot.transport.base import (
    GeoPoint,
    IncomingMessage,
    PhotoAttachment,
    Transport,
)

logger = logging.getLogger(__name__)

#: Ключ kv-записи с состоянием Long Poll ({"server": ..., "key": ..., "ts": ...})
KV_KEY = "longpoll"

#: peer_id чатов (бесед) начинается с 2e9 — такие события игнорируются (спека §3)
_PEER_CHAT_START = 2_000_000_000

#: Время long-poll ожидания и таймаут HTTP-запроса (запас на ответ сервера)
_LONG_POLL_WAIT = 25
_HTTP_TIMEOUT = 35

#: Экспоненциальная задержка при сетевых ошибках: 1, 2, 4, ... максимум 60 c
_NET_DELAY_START = 1.0
_NET_DELAY_MAX = 60.0

#: Коды VK API: 6 — too many requests, 9 — flood control, 901 — нельзя писать первым
_RETRYABLE_CODES = frozenset({6, 9})
_CANNOT_WRITE_FIRST_CODE = 901
_SEND_RETRIES = 3

#: Фатальные коды API: 5 — неверный токен, 15 — нет доступа (продолжать бессмысленно)
_FATAL_API_CODES = frozenset({5, 15})

#: Пауза перед повтором после failed-ответов Long Poll (защита от плотного цикла)
_FAILED_DELAY = 1.0


def _pick_best_size(photo: dict) -> dict:
    """Выбирает из photo['sizes'] запись максимального размера.

    Максимум по width, при равенстве — по height; записи без размеров
    считаются нулевыми.
    """
    return max(photo.get("sizes") or [{}], key=lambda s: (s.get("width", 0), s.get("height", 0)))


def parse_photo_attachments(attachments: object) -> list[PhotoAttachment]:
    """Разбирает message['attachments'] в список фото-вложений.

    Накопители: вложения не-photo типов игнорируются; для каждого photo
    берётся url максимального размера (см. `_pick_best_size`), owner_id,
    id и access_key (если есть).
    """
    photos: list[PhotoAttachment] = []
    if not isinstance(attachments, list):
        return photos
    for att in attachments:
        if not isinstance(att, dict) or att.get("type") != "photo":
            continue
        photo = att.get("photo")
        if not isinstance(photo, dict):
            continue
        best = _pick_best_size(photo)
        url = best.get("url")
        if not url:
            continue
        try:
            owner_id = int(photo.get("owner_id", 0))
            photo_id = int(photo.get("id", 0))
        except (TypeError, ValueError):
            continue
        photos.append(
            PhotoAttachment(
                url=str(url),
                owner_id=owner_id,
                photo_id=photo_id,
                access_key=photo.get("access_key"),
            )
        )
    return photos


def _parse_geo(message: dict) -> GeoPoint | None:
    """Извлекает GeoPoint из message['geo']['coordinates'] (координаты могут быть строками)."""
    geo = message.get("geo")
    if not isinstance(geo, dict):
        return None
    coords = geo.get("coordinates")
    if not isinstance(coords, dict):
        return None
    try:
        lat = float(coords["latitude"])
        lon = float(coords["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    return GeoPoint(latitude=lat, longitude=lon)


def parse_event(raw: dict) -> IncomingMessage | None:
    """Чистая функция: событие Long Poll → нормализованное сообщение (или None).

    None для: type != 'message_new'; чатов (peer_id >= 2e9); from_id <= 0
    (исходящие бота и сообщества). Вложения без photo игнорируются.
    ``raw['object']`` может содержать 'message' (новый формат) либо быть
    самим сообщением (плоский формат).
    """
    if not isinstance(raw, dict) or raw.get("type") != "message_new":
        return None

    obj = raw.get("object")
    if not isinstance(obj, dict):
        return None
    message = obj.get("message") if isinstance(obj.get("message"), dict) else obj

    from_id = message.get("from_id", message.get("user_id"))
    if not isinstance(from_id, int) or from_id <= 0:
        return None

    peer_id = message.get("peer_id", from_id)
    if not isinstance(peer_id, int) or peer_id >= _PEER_CHAT_START:
        return None

    message_id = message.get("id", message.get("message_id"))
    if message_id is not None:
        try:
            message_id = int(message_id)
        except (TypeError, ValueError):
            message_id = None

    try:
        date_utc = int(message.get("date") or 0)
    except (TypeError, ValueError):
        date_utc = 0

    return IncomingMessage(
        user_vk_id=from_id,
        text=message.get("text") or "",
        date_utc=date_utc,
        message_id=message_id,
        photos=parse_photo_attachments(message.get("attachments")),
        geo=_parse_geo(message),
    )


def _positive_random_id() -> int:
    """Положительный random_id из uuid4 (в пределах 63 бит — безопасно для API ВК)."""
    return uuid.uuid4().int & ((1 << 63) - 1)


def _exc_without_query(exc: Exception) -> str:
    """Сообщение исключения без query-строки: URL Long Poll содержит key (credential)."""
    return str(exc).split("?", 1)[0][:200]


class VkLongPollTransport(Transport):
    """Реализация Transport поверх Bots Long Poll API (requests + vk_api).

    Состояние server/key/ts — одна JSON-запись в kv под ключом ``longpoll``;
    при старте продолжаем с сохранённого ts, чтобы не терять накопленные
    за простой события (FR-9).
    """

    def __init__(
        self,
        cfg: Config,
        kv_get: Callable[[str], str | None],
        kv_set: Callable[[str, str], None],
    ) -> None:
        self._cfg = cfg
        self._kv_get = kv_get
        self._kv_set = kv_set
        self._vk = vk_api.VkApi(token=cfg.vk_group_token, api_version=cfg.vk_api_version)
        self._session = requests.Session()
        self._server: str | None = None
        self._key: str | None = None
        self._ts: int | None = None
        self._net_delay = _NET_DELAY_START
        #: Хук уведомления о failed=1 (потеря истории, FR-9) — устанавливает
        #: main.py: оркестратор отправляет алерт администраторам сообщества.
        self.on_history_lost: Callable[[str], None] | None = None
        self._restore_from_kv()

    # --- состояние Long Poll -------------------------------------------------

    def _restore_from_kv(self) -> None:
        """Восстанавливает server/key/ts из kv-записи; нет записи — остаём без соединения."""
        raw = self._kv_get(KV_KEY)
        if not raw:
            return
        try:
            record = json.loads(raw)
            self._server = record["server"]
            self._key = record["key"]
            self._ts = int(record["ts"])
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            logger.warning("Некорректная kv-запись %s, будет запрошен новый сервер", KV_KEY)
            self._server = None
            self._key = None
            self._ts = None

    def _save_state(self) -> None:
        """Сохраняет server/key/ts в kv одной JSON-записью."""
        self._kv_set(
            KV_KEY,
            json.dumps({"server": self._server, "key": self._key, "ts": self._ts}),
        )

    def _drop_connection(self) -> None:
        """Сбрасывает известные server/key: следующий шаг перезапросит getLongPollServer."""
        self._server = None
        self._key = None

    def _fetch_longpoll_server(self, *, update_ts: bool) -> None:
        """groups.getLongPollServer: обновляет server/key (и ts, если запрошено).

        failed=2 (истёк key) — ts сохраняем; failed=3 (история потеряна) —
        берём новый ts (update_ts=True).
        """
        resp = self._vk.method(
            "groups.getLongPollServer", {"group_id": self._cfg.vk_group_id}
        )
        self._server = str(resp["server"])
        self._key = str(resp["key"])
        if update_ts or self._ts is None:
            self._ts = int(resp["ts"])
        self._save_state()
        logger.info("Long Poll сервер получен (ts=%s)", self._ts)

    def _poll_url(self) -> str:
        """URL Long Poll: https://{server}; сервер ВК приходит без схемы."""
        assert self._server is not None
        server = self._server
        if not server.startswith(("http://", "https://")):
            server = f"https://{server}"
        return server

    # --- Transport -----------------------------------------------------------

    def poll(self) -> list[IncomingMessage]:
        """Блокирующе ждёт пакет событий; обрабатывает failed=1/2/3 и сетевые сбои.

        failed=1 — новый ts (история потеряна): kv_set + ERROR-лог, продолжаем;
        failed=2 — перезапрос server/key с сохранением ts; failed=3 — полный
        перезапрос с новым ts; сетевые ошибки — экспоненциальная задержка
        1, 2, 4, ... максимум 60 c, возврат [].
        """
        while True:
            try:
                if self._server is None or self._key is None or self._ts is None:
                    self._fetch_longpoll_server(update_ts=False)
                resp = self._session.get(
                    self._poll_url(),
                    params={
                        "act": "a_check",
                        "key": self._key,
                        "ts": self._ts,
                        "wait": _LONG_POLL_WAIT,
                    },
                    timeout=_HTTP_TIMEOUT,
                ).json()
                if not isinstance(resp, dict):
                    raise ValueError(f"неожиданный ответ Long Poll: {resp!r:.200}")
            except (requests.RequestException, ValueError, KeyError) as exc:
                self._handle_poll_failure(exc)
                return []
            except vk_api.VkApiError as exc:
                # Коды 5/15 (неверный токен / нет доступа) фатальны — боту
                # продолжать бессмысленно, поднимаем исключение наружу.
                if getattr(exc, "code", None) in _FATAL_API_CODES:
                    logger.critical("Фатальная ошибка API (код %s) — остановка", getattr(exc, "code", None))
                    raise
                self._handle_poll_failure(exc)
                return []

            self._net_delay = _NET_DELAY_START  # успешный HTTP-ответ — сброс задержки

            failed = resp.get("failed")
            raw_ts = resp.get("ts")
            if not failed:
                self._ts = int(raw_ts) if raw_ts is not None else self._ts
                self._save_state()
                updates = resp.get("updates") or []
                return [
                    msg
                    for raw_event in updates
                    if (msg := parse_event(raw_event)) is not None
                ]

            if failed == 1:
                # История событий потеряна, сервер выдал новый ts (FR-9).
                if raw_ts is None:
                    logger.error("Long Poll failed=1 без ts; перезапрашиваем сервер")
                    self._drop_connection()
                    time.sleep(_FAILED_DELAY)
                    continue
                self._ts = int(raw_ts)
                self._save_state()
                logger.error(
                    "Long Poll failed=1: события потеряны, продолжаем с ts=%s", self._ts
                )
                if self.on_history_lost is not None:
                    try:
                        self.on_history_lost(str(raw_ts))
                    except Exception:  # noqa: BLE001 — хук не должен ронять poll
                        logger.exception("on_history_lost упал с ошибкой")
                time.sleep(_FAILED_DELAY)
                continue
            if failed == 2:
                logger.warning("Long Poll failed=2: истёк key, перезапрашиваем server/key")
                self._drop_connection()
                time.sleep(_FAILED_DELAY)
                continue
            if failed == 3:
                logger.warning("Long Poll failed=3: полная перерегистрация Long Poll")
                self._drop_connection()
                self._ts = None
                time.sleep(_FAILED_DELAY)
                continue
            logger.error("Неизвестный failed=%r от Long Poll сервера", failed)
            self._drop_connection()
            time.sleep(_FAILED_DELAY)
            continue

    def _handle_poll_failure(self, exc: Exception) -> None:
        """Лог + экспоненциальная пауза при сетевом/API-сбое опроса (FR-8).

        Сообщение логируется без query-строки: URL Long Poll содержит key
        (credential, ревью 1C P2).
        """
        logger.error(
            "Сбой Long Poll: %s: %s; пауза %s с",
            type(exc).__name__,
            _exc_without_query(exc),
            self._net_delay,
        )
        time.sleep(self._net_delay)
        self._net_delay = min(self._net_delay * 2, _NET_DELAY_MAX)

    def send_text(
        self, user_vk_id: int, text: str, keyboard: dict | None = None
    ) -> None:
        """messages.send: текст + random_id из uuid4; клавиатура кодируется в JSON.

        Коды 6/9 — повтор до 3 раз с задержкой attempt секунд; 901 — WARNING
        и пропуск; прочие коды — исключение наружу.
        """
        values: dict[str, object] = {
            "peer_id": user_vk_id,
            "message": text,
            "random_id": _positive_random_id(),
        }
        if keyboard is not None:
            values["keyboard"] = json.dumps(keyboard, ensure_ascii=False)
        self._api_with_retry("messages.send", values)
        logger.debug("Текст отправлен user_vk_id=%s", user_vk_id)

    def send_document(self, user_vk_id: int, path: Path) -> None:
        """Отправляет файл документом: загрузка VkUpload + messages.send с attachment.

        document_message у vk_api только загружает документ (docs.save), поэтому
        доставку делаем вторым вызовом messages.send c attachment "doc<owner>_<id>".
        """
        upload = vk_api.VkUpload(self._vk)
        uploaded = upload.document_message(doc=str(path), title=path.name, peer_id=user_vk_id)
        doc = uploaded.get("doc") or {}
        values: dict[str, object] = {
            "peer_id": user_vk_id,
            "random_id": _positive_random_id(),
            "attachment": f"doc{doc.get('owner_id')}_{doc.get('id')}",
        }
        self._api_with_retry("messages.send", values)
        logger.debug("Документ %s отправлен user_vk_id=%s", path.name, user_vk_id)

    def refresh_message_photos(self, message_id: int) -> list[PhotoAttachment]:
        """messages.getById: свежие фото-ссылки сообщения (для истёкших url, FR-9).

        Актуальный параметр API — ``message_ids`` (CSV), не ``message_id``
        (ревью 1C P1).
        """
        resp = self._api_with_retry(
            "messages.getById", {"message_ids": str(message_id)}
        )
        items = (resp or {}).get("items") or []
        if not items:
            return []
        return parse_photo_attachments(items[0].get("attachments"))

    # --- вспомогательное ------------------------------------------------------

    def _api_with_retry(self, method: str, values: dict[str, object]) -> object:
        """Вызов метода VK API с политикой повторов для кодов 6/9 и пропуском 901.

        Классы исключений — из исходников vk_api 11.10.1: ошибки API приходят
        как vk_api.ApiError с атрибутом ``code`` (error_code).
        """
        attempt = 0
        while True:
            try:
                return self._vk.method(method, values)
            except vk_api.ApiError as exc:
                code = getattr(exc, "code", None)
                if code == _CANNOT_WRITE_FIRST_CODE:
                    logger.warning(
                        "%s: нельзя писать первым user-у (код 901) — пропуск", method
                    )
                    return None
                if code in _RETRYABLE_CODES and attempt < _SEND_RETRIES:
                    attempt += 1
                    logger.warning(
                        "%s: код %s, повтор %d/%d через %d с", method, code, attempt,
                        _SEND_RETRIES, attempt,
                    )
                    time.sleep(attempt)
                    continue
                raise

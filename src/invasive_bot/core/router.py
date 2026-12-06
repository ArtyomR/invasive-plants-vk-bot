"""Маршрутизация: разбор команд/кнопок/состояний, пакетная обработка (FR-8, FR-9)."""

from __future__ import annotations

import logging
import time

from invasive_bot import texts
from invasive_bot.core import handlers
from invasive_bot.core.handlers import Context
from invasive_bot.models import State
from invasive_bot.storage import sessions
from invasive_bot.transport.base import IncomingMessage

logger = logging.getLogger(__name__)


def parse_command(text: str) -> str | None:
    """Первая «/команда» текста или None; не входящая в COMMANDS → None."""
    if not text.startswith("/"):
        return None
    token = text.split()[0].lower()
    return token if token in handlers.COMMANDS else None


def handle_message(ctx: Context, msg: IncomingMessage) -> None:
    """Одно сообщение: команда → кнопка → обработчик состояния (§6)."""
    logger.info(
        "Сообщение от %s: текст=%d симв., фото=%d, geo=%s",
        msg.user_vk_id, len(msg.text), len(msg.photos), msg.geo is not None,
    )  # обязательное событие журнала (§12)
    text = msg.text.strip()
    session = sessions.get_session(ctx.conn, msg.user_vk_id)

    command = parse_command(text)
    if command is not None:
        handlers.COMMANDS[command](ctx, session, msg)
        return

    action = handlers.BUTTON_ACTIONS.get(text.lower())
    if action is not None:
        handlers.STATE_HANDLERS[session.state](ctx, session, msg, action)
        return

    handlers.STATE_HANDLERS[session.state](ctx, session, msg)


def handle_batch(ctx: Context, msgs: list[IncomingMessage]) -> None:
    """Пакет событий: уведомление о простое (FR-9) + отказоустойчивая обработка (FR-8).

    Сбой одного сообщения не останавливает пакет: лог + GENERIC_ERROR
    пользователю; основной цикл продолжается.
    """
    threshold = ctx.cfg.downtime_threshold_min * 60
    now = int(time.time())

    for msg in msgs:
        # один раз на пользователя на весь эпизод простоя (set живёт в Context,
        # а не в пакете — очередь ВК может прийти несколькими a_check-ответами)
        if (
            msg.date_utc
            and msg.user_vk_id not in ctx.downtime_notified
            and now - msg.date_utc > threshold
        ):
            ctx.downtime_notified.add(msg.user_vk_id)
            try:
                ctx.transport.send_text(msg.user_vk_id, texts.DOWNTIME_NOTICE)
            except Exception:  # noqa: BLE001 — уведомление не блокирует обработку
                logger.exception(
                    "Не удалось отправить уведомление о простое user %s", msg.user_vk_id
                )

        try:
            handle_message(ctx, msg)
        except Exception:  # noqa: BLE001 — падение одного сообщения не валит цикл
            logger.exception("Ошибка обработки сообщения от %s", msg.user_vk_id)
            try:
                ctx.transport.send_text(msg.user_vk_id, texts.GENERIC_ERROR)
            except Exception:  # noqa: BLE001
                logger.exception(
                    "Не удалось отправить GENERIC_ERROR user %s", msg.user_vk_id
                )

    if not msgs:
        return
    logger.debug("Пакет обработан: %d сообщений", len(msgs))

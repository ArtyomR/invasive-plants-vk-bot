"""Точка входа бота: конфиг, БД, Long Poll-цикл (запуск: python -m invasive_bot)."""

from __future__ import annotations

import logging
import time
from functools import partial

from invasive_bot import texts
from invasive_bot.config import load_config
from invasive_bot.core.handlers import Context
from invasive_bot.core.router import handle_batch
from invasive_bot.logging_setup import setup_logging
from invasive_bot.storage import db
from invasive_bot.transport.vk_longpoll import VkLongPollTransport

logger = logging.getLogger("invasive_bot")


def notify_admins_history_lost(ctx: Context) -> None:
    """Алерт администраторам при потере истории Long Poll (FR-9, §15.8)."""
    for admin_id in sorted(ctx.cfg.admin_vk_ids):
        try:
            ctx.transport.send_text(admin_id, texts.ADMIN_HISTORY_LOST)
        except Exception:  # noqa: BLE001 — алерт не должен ронять poll()
            logger.exception("Не удалось уведомить админа %s о failed=1", admin_id)


def run() -> None:
    """Собрать компоненты и крутить основной цикл до KeyboardInterrupt."""
    cfg = load_config()
    setup_logging(cfg.log_dir, cfg.log_level)
    logger.info(
        "Старт бота: group_id=%s, api=%s, БД=%s",
        cfg.vk_group_id, cfg.vk_api_version, cfg.db_path,
    )

    conn = db.connect(cfg.db_path)
    db.init_db(conn)
    transport = VkLongPollTransport(
        cfg,
        kv_get=partial(db.get_kv, conn),
        kv_set=partial(db.set_kv, conn),
    )
    ctx = Context(cfg=cfg, conn=conn, transport=transport)
    transport.on_history_lost = lambda _ts: notify_admins_history_lost(ctx)

    logger.info("Бот запущен, ожидание событий…")
    first_batch = True
    try:
        while True:
            batch = transport.poll()
            if first_batch:
                first_batch = False
                stamps = [m.date_utc for m in batch if m.date_utc]
                if stamps:
                    age_min = max(0, (int(time.time()) - min(stamps)) // 60)
                    logger.info(
                        "Догоняющая очередь после старта: %d сообщений, "
                        "старейшему ~%d мин (FR-9)",
                        len(batch), age_min,
                    )
            handle_batch(ctx, batch)
    except KeyboardInterrupt:
        logger.info("Остановка по Ctrl+C")
    finally:
        conn.close()
        logger.info("Соединение с БД закрыто")


if __name__ == "__main__":
    run()

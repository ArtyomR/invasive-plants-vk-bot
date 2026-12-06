"""Фейковый транспорт для тестов ядра: очередь сообщений, журнал отправок, сбоя Long Poll.

Сеть не трогает; состояние kv эмулируется обычным словарём (FR-9 — имитация
failed=1/2/3 ответов Long Poll).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from invasive_bot.transport.base import IncomingMessage, PhotoAttachment, Transport

_KV_KEY = "longpoll"


@dataclass
class SentRecord:
    """Одна отправка через send_text/send_document (для assert'ов в тестах)."""

    kind: str  # 'text' | 'document'
    user_vk_id: int
    text: str | None = None
    path: Path | None = None
    keyboard: dict | None = None


class FakeTransport(Transport):
    """Транспорт-заглушка: выдаёт заранее pushed-сообщения и пишет отправки в sent."""

    def __init__(self) -> None:
        self.queue: list[IncomingMessage] = []
        self.sent: list[SentRecord] = []
        #: (1, new_ts) → poll() сохраняет ts через kv_set и вернёт [];
        #: (2, None)/(3, None) → poll() сбрасывает server/key в kv-записи и вернёт [];
        #: None → обычный режим: выдать и опустошить queue.
        self.poll_failure: tuple[int, str | None] | None = None
        self.kv: dict[str, str] = {}
        self.refresh_map: dict[int, list[PhotoAttachment]] = {}
        self.raise_on_send: Exception | None = None

    # --- управление в тестах --------------------------------------------------

    def push(self, *msgs: IncomingMessage) -> None:
        """Добавляет сообщения в очередь выдачи poll()."""
        self.queue.extend(msgs)

    def kv_get(self, key: str) -> str | None:
        """Эмуляция kv-чтения (совместима с конструктором VkLongPollTransport)."""
        return self.kv.get(key)

    def kv_set(self, key: str, value: str) -> None:
        """Эмуляция kv-записи."""
        self.kv[key] = value

    # --- Transport ------------------------------------------------------------

    def poll(self) -> list[IncomingMessage]:
        """Выдаёт пакет сообщений согласно poll_failure (см. атрибут)."""
        if self.poll_failure is not None:
            code, new_ts = self.poll_failure
            record = json.loads(self.kv[_KV_KEY]) if _KV_KEY in self.kv else {}
            if code == 1:
                record["ts"] = int(new_ts) if new_ts is not None else 0
                self.kv[_KV_KEY] = json.dumps(record)
            else:  # failed=2/3 — сброс сохранённых server/key
                record.pop("server", None)
                record.pop("key", None)
                self.kv[_KV_KEY] = json.dumps(record)
            return []

        msgs = self.queue
        self.queue = []
        return msgs

    def send_text(
        self, user_vk_id: int, text: str, keyboard: dict | None = None
    ) -> None:
        """Записывает текстовую отправку в sent (или бросает raise_on_send)."""
        if self.raise_on_send is not None:
            raise self.raise_on_send
        self.sent.append(
            SentRecord(kind="text", user_vk_id=user_vk_id, text=text, keyboard=keyboard)
        )

    def send_document(self, user_vk_id: int, path: Path) -> None:
        """Записывает документ-отправку в sent (или бросает raise_on_send)."""
        if self.raise_on_send is not None:
            raise self.raise_on_send
        self.sent.append(SentRecord(kind="document", user_vk_id=user_vk_id, path=path))

    def refresh_message_photos(self, message_id: int) -> list[PhotoAttachment]:
        """Возвращает копию списка из refresh_map (пустой список для неизвестных id)."""
        return list(self.refresh_map.get(message_id, []))

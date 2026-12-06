"""Контракты транспортного слоя: события ВК, исходящие сообщения, Transport.

Контракт из PLAN.md — сигнатуры менять нельзя без правки плана.
Сетевой код ВК живёт в vk_longpoll.py; тесты используют fake.py.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from pathlib import Path


def make_keyboard(rows: list[list[str]], one_time: bool = True) -> dict:
    """Клавиатура ВК из строк текстовых кнопок."""
    return {
        "one_time": one_time,
        "buttons": [
            [{"action": {"type": "text", "label": label}, "color": "primary"} for label in row]
            for row in rows
        ],
    }


def hide_keyboard() -> dict:
    """Клавиатура, скрывающая прежние кнопки."""
    return {"one_time": True, "buttons": []}


@dataclass
class GeoPoint:
    latitude: float
    longitude: float


@dataclass
class PhotoAttachment:
    """Фото-вложение сообщения; url — максимальный доступный размер."""

    url: str
    owner_id: int
    photo_id: int
    access_key: str | None = None


@dataclass
class IncomingMessage:
    """Нормализованное личное сообщение от пользователя."""

    user_vk_id: int
    text: str  # '' если текста нет
    date_utc: int  # unix ts от сервера ВК
    message_id: int | None
    photos: list[PhotoAttachment] = field(default_factory=list)
    geo: GeoPoint | None = None


class Transport(abc.ABC):
    """Транспорт: получение событий и отправка сообщений ВК."""

    @abc.abstractmethod
    def poll(self) -> list[IncomingMessage]:
        """Блокирующе ждёт события; возвращает пакет (может быть пустым).

        Внутри: переподключения с экспоненциальной задержкой, обработка
        failed=1/2/3, сохранение server/key/ts через kv-колбэки (FR-9).
        """

    @abc.abstractmethod
    def send_text(
        self, user_vk_id: int, text: str, keyboard: dict | None = None
    ) -> None:
        """Отправить текст (код 6/9 → повтор с задержкой, макс 3; 901 → пропуск)."""

    @abc.abstractmethod
    def send_document(self, user_vk_id: int, path: Path) -> None:
        """Отправить файл (CSV-экспорт админу)."""

    @abc.abstractmethod
    def refresh_message_photos(self, message_id: int) -> list[PhotoAttachment]:
        """messages.getById: свежие ссылки на фото-вложения сообщения."""

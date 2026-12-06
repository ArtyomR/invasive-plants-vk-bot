"""Общие доменные типы: состояния FSM, сессия диалога, отчёт.

Контракт из PLAN.md — сигнатуры менять нельзя без правки плана.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class State(str, Enum):
    """Состояния диалога (спецификация §6)."""

    IDLE = "IDLE"
    PHOTOS = "PHOTOS"
    LOCATION = "LOCATION"
    COMMENT = "COMMENT"
    CONFIRM = "CONFIRM"


class Action(str, Enum):
    """Действия, переводящие FSM из состояния в состояние."""

    GOT_PHOTOS = "GOT_PHOTOS"
    DONE = "DONE"
    GOT_LOCATION = "GOT_LOCATION"
    GOT_COMMENT = "GOT_COMMENT"
    SKIP = "SKIP"
    CONFIRMED = "CONFIRMED"
    RESTART = "RESTART"
    CANCEL = "CANCEL"
    START = "START"


@dataclass
class Session:
    """Состояние диалога пользователя (таблица sessions)."""

    user_vk_id: int
    state: State = State.IDLE
    # Пути фото относительно photos_dir, всегда с '/'
    draft_photos: list[str] = field(default_factory=list)
    draft_lat: float | None = None
    draft_lon: float | None = None
    draft_source: str | None = None  # 'geo' | 'text'
    draft_comment: str | None = None
    repeat_count: int = 0


@dataclass
class Report:
    """Сохранённый отчёт (таблица reports)."""

    id: int | None
    user_vk_id: int
    created_utc: str  # ISO 8601 UTC
    created_local: str  # ISO 8601 локальное время
    latitude: float
    longitude: float
    coords_source: str  # 'geo' | 'text' | 'geo_out' | 'text_out' (вне зоны, FR-4)
    comment: str | None
    # Пути фото относительно photos_dir, всегда с '/'
    photo_paths: list[str]
    status: str = "new"

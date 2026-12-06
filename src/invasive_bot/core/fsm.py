"""Конечный автомат диалога (спецификация §6).

Чистая логика без I/O: таблица переходов State × Action → State.
None означает недопустимый переход — вызывающий код оставляет состояние
без изменения и переспрашивает пользователя.
"""

from __future__ import annotations

from invasive_bot.models import Action, State

__all__ = ["transition"]

# Шаги основного сценария (без глобальных команд START/CANCEL).
_STEP_TRANSITIONS: dict[tuple[State, Action], State] = {
    (State.IDLE, Action.GOT_PHOTOS): State.PHOTOS,
    (State.PHOTOS, Action.GOT_PHOTOS): State.PHOTOS,
    (State.PHOTOS, Action.DONE): State.LOCATION,
    (State.LOCATION, Action.GOT_LOCATION): State.COMMENT,
    (State.COMMENT, Action.GOT_COMMENT): State.CONFIRM,
    (State.COMMENT, Action.SKIP): State.CONFIRM,
    (State.CONFIRM, Action.CONFIRMED): State.IDLE,
    (State.CONFIRM, Action.RESTART): State.PHOTOS,
}

# Глобальные команды: START из любого состояния → PHOTOS (сброс к шагу фото),
# CANCEL из любого состояния → IDLE (включая IDLE+CANCEL → IDLE).
_GLOBAL_TRANSITIONS: dict[tuple[State, Action], State] = {
    (state, Action.START): State.PHOTOS for state in State
} | {
    (state, Action.CANCEL): State.IDLE for state in State
}

_TRANSITIONS: dict[tuple[State, Action], State] = (
    _STEP_TRANSITIONS | _GLOBAL_TRANSITIONS
)


def transition(state: State, action: Action) -> State | None:
    """Возвращает новое состояние FSM по таблице переходов (спецификация §6).

    Аргументы не изменяются; I/O и побочных эффектов нет.

    Args:
        state: текущее состояние диалога.
        action: событие (шаг сценария или глобальная команда).

    Returns:
        Новое состояние State или None, если пара (state, action) не входит
        в таблицу переходов (например, PHOTOS+GOT_LOCATION, IDLE+DONE).
    """
    return _TRANSITIONS.get((state, action))

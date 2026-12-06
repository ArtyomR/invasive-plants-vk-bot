"""Тесты конечного автомата: таблица переходов из спецификации §6."""

from __future__ import annotations

from itertools import product

import pytest

from invasive_bot.core.fsm import transition
from invasive_bot.models import Action, State


@pytest.mark.parametrize(
    ("state", "action", "expected"),
    [
        # Строки таблицы переходов (спецификация §6)
        (State.IDLE, Action.START, State.PHOTOS),
        (State.IDLE, Action.GOT_PHOTOS, State.PHOTOS),
        (State.IDLE, Action.CANCEL, State.IDLE),
        (State.PHOTOS, Action.GOT_PHOTOS, State.PHOTOS),
        (State.PHOTOS, Action.DONE, State.LOCATION),
        (State.LOCATION, Action.GOT_LOCATION, State.COMMENT),
        (State.COMMENT, Action.GOT_COMMENT, State.CONFIRM),
        (State.COMMENT, Action.SKIP, State.CONFIRM),
        (State.CONFIRM, Action.CONFIRMED, State.IDLE),
        (State.CONFIRM, Action.RESTART, State.PHOTOS),
        # CANCEL из PHOTOS/LOCATION/COMMENT/CONFIRM → IDLE
        (State.PHOTOS, Action.CANCEL, State.IDLE),
        (State.LOCATION, Action.CANCEL, State.IDLE),
        (State.COMMENT, Action.CANCEL, State.IDLE),
        (State.CONFIRM, Action.CANCEL, State.IDLE),
    ],
)
def test_transition_table(
    state: State, action: Action, expected: State
) -> None:
    """Каждая строка таблицы переходов даёт указанное состояние."""
    assert transition(state, action) is expected


@pytest.mark.parametrize("state", list(State), ids=lambda s: s.value)
def test_start_from_any_state(state: State) -> None:
    """START из любого из 5 состояний переводит в PHOTOS."""
    assert transition(state, Action.START) is State.PHOTOS


@pytest.mark.parametrize("state", list(State), ids=lambda s: s.value)
def test_cancel_from_any_state(state: State) -> None:
    """CANCEL из любого состояния (включая IDLE) приводит к IDLE."""
    assert transition(state, Action.CANCEL) is State.IDLE


@pytest.mark.parametrize(
    ("state", "action"),
    [
        # IDLE: шаги сценария до старта недопустимы
        (State.IDLE, Action.DONE),
        (State.IDLE, Action.GOT_LOCATION),
        (State.IDLE, Action.GOT_COMMENT),
        (State.IDLE, Action.SKIP),
        (State.IDLE, Action.CONFIRMED),
        (State.IDLE, Action.RESTART),
        # PHOTOS
        (State.PHOTOS, Action.GOT_LOCATION),
        (State.PHOTOS, Action.GOT_COMMENT),
        (State.PHOTOS, Action.SKIP),
        (State.PHOTOS, Action.CONFIRMED),
        (State.PHOTOS, Action.RESTART),
        # LOCATION
        (State.LOCATION, Action.GOT_PHOTOS),
        (State.LOCATION, Action.DONE),
        (State.LOCATION, Action.GOT_COMMENT),
        (State.LOCATION, Action.SKIP),
        (State.LOCATION, Action.CONFIRMED),
        (State.LOCATION, Action.RESTART),
        # COMMENT
        (State.COMMENT, Action.GOT_PHOTOS),
        (State.COMMENT, Action.GOT_LOCATION),
        (State.COMMENT, Action.DONE),
        (State.COMMENT, Action.CONFIRMED),
        (State.COMMENT, Action.RESTART),
        # CONFIRM
        (State.CONFIRM, Action.GOT_PHOTOS),
        (State.CONFIRM, Action.GOT_LOCATION),
        (State.CONFIRM, Action.GOT_COMMENT),
        (State.CONFIRM, Action.SKIP),
        (State.CONFIRM, Action.DONE),
    ],
)
def test_invalid_transition_returns_none(state: State, action: Action) -> None:
    """Все прочие комбинации, кроме таблицы переходов, дают None."""
    assert transition(state, action) is None


def test_exhaustive_table() -> None:
    """Полная проверка всех 45 комбинаций State × Action на соответствие спеке.

    Допустимы только: START из любого состояния → PHOTOS; CANCEL из любого
    состояния → IDLE; плюс 8 строк основного сценария. Всё остальное — None.
    """
    expected: dict[tuple[State, Action], State] = {
        (state, Action.START): State.PHOTOS
        for state in State
    } | {
        (state, Action.CANCEL): State.IDLE
        for state in State
    } | {
        (State.IDLE, Action.GOT_PHOTOS): State.PHOTOS,
        (State.PHOTOS, Action.GOT_PHOTOS): State.PHOTOS,
        (State.PHOTOS, Action.DONE): State.LOCATION,
        (State.LOCATION, Action.GOT_LOCATION): State.COMMENT,
        (State.COMMENT, Action.GOT_COMMENT): State.CONFIRM,
        (State.COMMENT, Action.SKIP): State.CONFIRM,
        (State.CONFIRM, Action.CONFIRMED): State.IDLE,
        (State.CONFIRM, Action.RESTART): State.PHOTOS,
    }

    for state, action in product(State, Action):
        assert transition(state, action) == expected.get((state, action)), (
            f"{state.value} + {action.value}"
        )

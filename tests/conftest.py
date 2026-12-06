"""Общие фикстуры тестов. Редактирует только оркестратор (см. PLAN.md)."""

from __future__ import annotations

from pathlib import Path

import pytest

from invasive_bot.config import Config


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    """Конфиг с путями во временном каталоге."""
    return Config(
        vk_group_token="test-token",
        vk_group_id=1,
        db_path=tmp_path / "bot.db",
        photos_dir=tmp_path / "photos",
        log_dir=tmp_path / "logs",
        admin_vk_ids=frozenset({111}),
    )

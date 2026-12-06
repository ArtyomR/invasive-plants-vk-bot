"""Конфигурация бота: чтение .env, валидация обязательных переменных."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Корень проекта: src/invasive_bot/config.py → vk-bot/
ROOT_DIR = Path(__file__).resolve().parents[2]


class ConfigError(Exception):
    """Ошибка конфигурации: отсутствует или неверна обязательная переменная."""


@dataclass(frozen=True)
class Config:
    vk_group_token: str
    vk_group_id: int
    vk_api_version: str = "5.199"
    db_path: Path = ROOT_DIR / "data" / "bot.db"
    photos_dir: Path = ROOT_DIR / "data" / "photos"
    log_dir: Path = ROOT_DIR / "logs"
    log_level: str = "INFO"
    admin_vk_ids: frozenset[int] = frozenset()
    zone_min_lat: float = 41.0
    zone_max_lat: float = 82.0
    zone_min_lon: float = 19.0
    zone_max_lon: float = 190.0
    max_photos: int = 5
    downtime_threshold_min: int = 15


def _env_int(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} должно быть целым числом, получено: {raw!r}") from exc


def _env_float(name: str, default: float) -> float:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} должно быть числом, получено: {raw!r}") from exc


def _env_path(name: str, default: Path) -> Path:
    raw = (os.getenv(name) or "").strip()
    return Path(raw) if raw else default


def load_config(env_file: Path | None = None) -> Config:
    """Читает .env (или указанный файл) и валидирует обязательные поля.

    Ошибки обязательных переменных — ConfigError при старте, не в рантайме.
    """
    if env_file is not None:
        load_dotenv(env_file)
    else:
        load_dotenv()

    token = (os.getenv("VK_GROUP_TOKEN") or "").strip()
    if not token:
        raise ConfigError(
            "Не задан VK_GROUP_TOKEN. Скопируйте .env.example в .env и заполните."
        )

    raw_group_id = (os.getenv("VK_GROUP_ID") or "").strip()
    if not raw_group_id.isdigit():
        raise ConfigError(
            "Не задан (или неверный) VK_GROUP_ID — положительное целое число."
        )

    admin_ids = frozenset(
        int(part)
        for part in (os.getenv("ADMIN_VK_IDS") or "").replace(" ", "").split(",")
        if part.isdigit()
    )

    return Config(
        vk_group_token=token,
        vk_group_id=int(raw_group_id),
        vk_api_version=(os.getenv("VK_API_VERSION") or "5.199").strip(),
        db_path=_env_path("DB_PATH", ROOT_DIR / "data" / "bot.db"),
        photos_dir=_env_path("PHOTOS_DIR", ROOT_DIR / "data" / "photos"),
        log_dir=_env_path("LOG_DIR", ROOT_DIR / "logs"),
        log_level=(os.getenv("LOG_LEVEL") or "INFO").strip().upper(),
        admin_vk_ids=admin_ids,
        zone_min_lat=_env_float("ZONE_MIN_LAT", 41.0),
        zone_max_lat=_env_float("ZONE_MAX_LAT", 82.0),
        zone_min_lon=_env_float("ZONE_MIN_LON", 19.0),
        zone_max_lon=_env_float("ZONE_MAX_LON", 190.0),
        max_photos=_env_int("MAX_PHOTOS", 5),
        downtime_threshold_min=_env_int("DOWNTIME_THRESHOLD_MIN", 15),
    )

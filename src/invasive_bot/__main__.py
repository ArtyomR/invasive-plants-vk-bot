"""Запуск через `python -m invasive_bot`."""

import sys

from invasive_bot.config import ConfigError

try:
    from invasive_bot.main import run

    run()
except ConfigError as exc:
    # Понятная ошибка при старте без traceback (спецификация §10)
    print(f"Ошибка конфигурации: {exc}", file=sys.stderr)
    sys.exit(1)

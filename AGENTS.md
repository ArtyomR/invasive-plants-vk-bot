# AGENTS.md — чат-бот ВК «Инвазивные растения»

## Python on this machine (Windows — обязательно, не удалять)

- `python` и `python3` → Python 3.14.6 (Python Install Manager; shim
  `C:\Users\MSI\AppData\Local\Python\bin`). При ошибках вызова сначала проверяй
  `python -c "import sys; print(sys.executable)"` — не переустанавливай Python.
- Проектный интерпретатор: `C:\Artyom\Projects\Invasive plants AI-detection\vk-bot\.venv\Scripts\python.exe`
  (Windows: `Scripts\`, не `bin\`; активация в Git Bash: `source .venv/Scripts/activate`).
- `pip` вызывай только как `python -m pip`.
- Если `python` недоступен — используй `py`. Python из Microsoft Store не ставить.
- Новые окружения — через uv: `uv venv`, `uv run`.

## Специфика проекта

### Документы-источники (читать перед работой)

- `SPECIFICATION.md` — утверждённая спецификация (2026-12-06). Требования FR-1…FR-9.
- `PLAN.md` — план этапов, матрица владения файлами, контракты интерфейсов.
  **Контракты из PLAN.md не менять** (сигнатуры `models.py`, `transport/base.py`,
  ключи `texts.py`).

### Запуск и тесты

- Окружение: `uv sync` (создаёт `.venv`), запуск бота: `uv run python -m invasive_bot`.
- Тесты: `uv run pytest -q`; с покрытием: `uv run pytest --cov=invasive_bot`.
- Требование: покрытие ветвей ≥ 90% для `coords, fsm, handlers, storage`.

### Стиль кода

- Python ≥ 3.12 синтаксис, type hints обязательны, `dataclass` вместо кортежей.
- Идентификаторы — английские; докстринги/комментарии — русские, по делу.
- Пользовательские тексты — только в `texts.py`, никакие строки пользователю
  не собираются в обработчиках.
- Никаких новых зависимостей без согласования (deps: `vk-api`, `pillow`,
  `python-dotenv`; dev: `pytest`, `pytest-cov`).
- Рантайм-данные (`data/`, `logs/`) в git не попадают; в БД хранятся
  пути относительно `photos_dir`, всегда с `/`.

### Архитектурные границы

- Слои: `transport/` (ВК) → `core/` (FSM, маршрутизация, обработчики) →
  `storage/` (SQLite) и `media/` (фото). Зависимости только сверху вниз.
- Сетевой код ВК — только в `transport/vk_longpoll.py`; ядро тестируется
  через `transport/fake.py` (FakeTransport).
- Состояние диалога хранится в БД (`sessions`), не в памяти процесса (FR-8).

### Рабочий процесс агентов

- Параллельные агенты работают строго в пределах своих файлов (матрица в PLAN.md);
  `tests/conftest.py` редактирует только оркестратор.
- Каждый этап: реализация → код-ревью (отчёт P0–P3) → тесты зелёные.
- `data/`, `logs/` и `.env` содержат персональные данные и токены — в логи
  и экспорт не выводить секреты.

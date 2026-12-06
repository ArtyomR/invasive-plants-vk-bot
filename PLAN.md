# План реализации: чат-бот «Инвазивные растения»

Основание: [SPECIFICATION.md](SPECIFICATION.md) (утверждена 2026-12-06).
Принцип: этапы 1A/1B/1C выполняются **параллельно тремя агентами** по строгим
контрактам из этого документа; владение файлами не пересекается; общие
контракты создаются заранее на этапе 0.

## Матрица владения файлами

| Этап | Исполнитель | Файлы (только их трогаем) |
|---|---|---|
| 0 | Оркестратор (последовательно, до всех агентов) | `pyproject.toml`, `.env.example`, `.gitignore`, `AGENTS.md`, `src/invasive_bot/__init__.py` и все `__init__.py`, `src/invasive_bot/config.py`, `src/invasive_bot/models.py`, `src/invasive_bot/texts.py`, `src/invasive_bot/logging_setup.py`, `src/invasive_bot/transport/base.py`, `tests/conftest.py`, `logs/`, `data/` (gitignore) |
| 1A | агент «storage» | `src/invasive_bot/storage/db.py`, `storage/reports.py`, `storage/sessions.py`, `tests/test_storage.py` |
| 1B | агент «core» | `src/invasive_bot/core/fsm.py`, `core/coords.py`, `tests/test_fsm.py`, `tests/test_coords.py` |
| 1C | агент «transport+media» | `src/invasive_bot/transport/vk_longpoll.py`, `transport/fake.py`, `src/invasive_bot/media/photos.py`, `tests/test_photos.py`, `tests/test_parse_event.py` |
| 2 | Оркестратор | `src/invasive_bot/core/handlers.py`, `core/router.py`, `src/invasive_bot/export.py`, `src/invasive_bot/main.py`, `tests/test_handlers.py`, `tests/test_export.py`, `README.md` |
| 3 | агенты-ревьюеры | код **не меняют**, только отчёты с находками |

Запреты для всех агентов: не редактировать `tests/conftest.py`, чужие файлы,
не добавлять зависимости в `pyproject.toml`, не менять сигнатуры контрактов.

## Этап 0 — каркас (оркестратор)

1. `pyproject.toml` (uv, src-layout, deps: `vk-api`, `pillow`, `python-dotenv`;
   dev: `pytest`, `pytest-cov`), `.env.example` из §10 спеки, `.gitignore`.
2. `config.py`: `dataclass Config` + `load_config()` (обязательные
   `VK_GROUP_TOKEN`/`VK_GROUP_ID`, ошибки — `ConfigError` с понятным текстом).
3. `models.py`: общие доменные типы (контракт ниже).
4. `texts.py`: **все** тексты бота, ключи ошибок зафиксированы.
5. `logging_setup.py`: RotatingFileHandler 5 МБ × 5 + консоль.
6. `transport/base.py`: контракт транспортного слоя.
7. `tests/conftest.py`: фикстура `cfg` (tmp_path).
8. `uv sync` → smoke `import invasive_bot`.

### Контракт: `models.py` (фиксируется, не менять)

```python
class State(str, Enum):
    IDLE = "IDLE"; PHOTOS = "PHOTOS"; LOCATION = "LOCATION"
    COMMENT = "COMMENT"; CONFIRM = "CONFIRM"

class Action(str, Enum):
    GOT_PHOTOS = "GOT_PHOTOS"; DONE = "DONE"; GOT_LOCATION = "GOT_LOCATION"
    GOT_COMMENT = "GOT_COMMENT"; SKIP = "SKIP"; CONFIRMED = "CONFIRMED"
    RESTART = "RESTART"; CANCEL = "CANCEL"; START = "START"

@dataclass
class Session:                    # == таблица sessions
    user_vk_id: int
    state: State = State.IDLE
    draft_photos: list[str] = field(default_factory=list)  # пути ОТНОСИТЕЛЬНО photos_dir, всегда '/'
    draft_lat: float | None = None
    draft_lon: float | None = None
    draft_source: str | None = None   # 'geo' | 'text'
    draft_comment: str | None = None  # добавлено на этапе 2 (FR-5): не хватало в §9
    repeat_count: int = 0

@dataclass
class Report:                     # == таблица reports
    id: int | None
    user_vk_id: int
    created_utc: str              # ISO 8601 UTC
    created_local: str            # ISO 8601 локальное время
    latitude: float
    longitude: float
    coords_source: str            # 'geo' | 'text'
    comment: str | None
    photo_paths: list[str]        # относительно photos_dir, '/'
    status: str = "new"
```

### Контракт: `transport/base.py` (фиксируется, не менять)

```python
@dataclass
class GeoPoint:
    latitude: float
    longitude: float

@dataclass
class PhotoAttachment:
    url: str          # ссылка на максимальный размер из sizes
    owner_id: int
    photo_id: int
    access_key: str | None = None

@dataclass
class IncomingMessage:
    user_vk_id: int
    text: str                      # '' если нет текста
    date_utc: int                  # unix ts от сервера ВК
    message_id: int | None
    photos: list[PhotoAttachment]
    geo: GeoPoint | None

def make_keyboard(rows: list[list[str]], one_time: bool = True) -> dict
def hide_keyboard() -> dict

class Transport(abc.ABC):
    @abc.abstractmethod
    def poll(self) -> list[IncomingMessage]:
        """Блокирующе ждёт события; возвращает пакет (может быть []).
        Внутри: переподключения, экспоненциальная задержка, обработка
        failed=1/2/3, сохранение ts через kv-колбэки (FR-9)."""

    @abc.abstractmethod
    def send_text(self, user_vk_id: int, text: str,
                  keyboard: dict | None = None) -> None:
        """Код 6/9 → повтор с задержкой (макс 3), 901 → лог + пропуск."""

    @abc.abstractmethod
    def send_document(self, user_vk_id: int, path: Path) -> None: ...

    @abc.abstractmethod
    def refresh_message_photos(self, message_id: int) -> list[PhotoAttachment]:
        """messages.getById: свежие ссылки на вложения сообщения."""
```

### Контракт: `config.py`

```python
@dataclass(frozen=True)
class Config:
    vk_group_token: str
    vk_group_id: int
    vk_api_version: str = "5.199"
    db_path: Path = ...            # <корень>/data/bot.db
    photos_dir: Path = ...         # <корень>/data/photos
    log_dir: Path = ...            # <корень>/logs
    log_level: str = "INFO"
    admin_vk_ids: frozenset[int] = frozenset()
    zone_min_lat: float = 41.0;  zone_max_lat: float = 82.0
    zone_min_lon: float = 19.0;  zone_max_lon: float = 190.0
    max_photos: int = 5
    downtime_threshold_min: int = 15
class ConfigError(Exception): ...
def load_config(env_file: Path | None = None) -> Config
```

### Контракт: ключи `texts.py`

`WELCOME, HELP, ASK_PHOTOS, PHOTO_ACCEPTED, TOO_MANY_PHOTOS, NOT_A_PHOTO,
ASK_LOCATION, ZONE_WARNING, ASK_COMMENT, CONFIRM_SUMMARY, THANK_YOU,
CANCELLED, MY_REPORTS_HEADER, NO_REPORTS, ADMIN_ONLY, EXPORT_DONE,
GENERIC_ERROR, PHOTO_FAILED, REPEAT_HINT, DOWNTIME_NOTICE` +
`ERRORS` = dict с ключами `empty, ambiguous, invalid_numbers, out_of_range,
zero_point` (значения — готовые строки пользователю).
`DOWNTIME_NOTICE = "Спасибо за информацию - сообщение обрабатывается."` —
дословно, утверждено заказчиком.

## Этап 1A — storage (агент)

- `storage/db.py`: `connect(db_path) -> sqlite3.Connection` (WAL, utf-8,
  `sqlite3.Row`), `init_db(conn)` (идемпотентно: `CREATE TABLE IF NOT EXISTS`
  схема §9 спеки + `kv`, `PRAGMA user_version`), `get_kv/set_kv`.
- `storage/reports.py`: `insert_report(conn, Report) -> int`;
  `update_photo_paths(conn, report_id, paths) -> None` (добавлено на этапе 2:
  постоянные имена фото зависят от id, известного только после insert);
  `count_reports(conn, user_vk_id) -> int`;
  `recent_reports(conn, user_vk_id, limit=3) -> list[Report]` (по убыванию даты);
  `iter_reports(conn) -> Iterator[Report]` (по возрастанию, для экспорта).
  `photo_paths` — JSON-массив в колонке `photo_paths`.
- `storage/sessions.py`: `get_session(conn, user_vk_id) -> Session`
  (создаёт IDLE-сессию, но **не пишет** в БД до первого `save_session`);
  `save_session` (UPSERT), `delete_session`.
- Тесты `tests/test_storage.py`: полный цикл отчёта (insert→read→export-итератор),
  kv get/set/перезапись, сессия get_or_create→save→delete, идемпотентность
  init_db на существующей БД, JSON-кругосветка photo_paths. In-memory/tmp_path БД.

## Этап 1B — core-logic (агент)

- `core/fsm.py`: чистая функция
  `transition(state: State, action: Action) -> State | None` (None = недопустимый переход).
  Таблица переходов (спека §6): `IDLE+START→PHOTOS`; `IDLE+GOT_PHOTOS→PHOTOS`;
  `PHOTOS+GOT_PHOTOS→PHOTOS`; `PHOTOS+DONE→LOCATION`; `LOCATION+GOT_LOCATION→COMMENT`;
  `COMMENT+GOT_COMMENT→CONFIRM`; `COMMENT+SKIP→CONFIRM`; `CONFIRM+CONFIRMED→IDLE`;
  `CONFIRM+RESTART→PHOTOS`; `CANCEL` из PHOTOS/LOCATION/COMMENT/CONFIRM→IDLE;
  `START` из любого состояния→PHOTOS; `IDLE+CANCEL→IDLE`; остальные → None.
- `core/coords.py`:
  `parse_coordinates(text: str) -> CoordParseResult`,
  `check_zone(lat, lon, cfg: Config) -> bool`.
  ```python
  @dataclass
  class CoordParseResult:
      lat: float | None = None
      lon: float | None = None
      error_code: str | None = None   # ключ в texts.ERRORS
  ```
  Правила разбора (спека FR-3/FR-4):
  - разделители пары: `;`, `,`, пробел; десятичный знак `.` или одна `,`;
  - неоднозначно (запятая и как десятичный знак, и как разделитель, напр.
    `55,7558, 37,6173`) → `error_code="ambiguous"`;
  - полушария: `N/S/E/W` перед или после числа + `°`, `N55.7558 E37.6173`,
    `55.7558° N 37.6173° E`; S/W → отрицательные;
  - пустой текст → `empty`; нечисловые токены → `invalid_numbers`;
  - широта вне ±90 / долгота вне ±180 → `out_of_range`; точка `0,0` → `zero_point`.
- Тесты: `tests/test_fsm.py` (все строки таблицы + недопустимые комбинации + START
  из каждого состояния), `tests/test_coords.py` (параметризация ≥ 25 кейсов:
  все форматы, границы диапазонов, `0, 0`, неоднозначные, мусор, пустая строка,
  `59.93, 30.33` с разным разделителем, русская локаль `59,93 30,33` — десятичные
  запятые).

## Этап 1C — transport+media (агент)

- `transport/vk_longpoll.py`:
  - `parse_event(raw: dict) -> IncomingMessage | None` — **чистая функция**,
    покрыть тестами: разворачивание `object.message`, `attachments[].photo`
    (выбор максимального `width` из `sizes`), `geo.coordinates` (строки → float),
    игнор не-личных сообщений (`peer_id >= 2000000000` — чаты), `from_id <= 0`,
    чужих типов событий.
  - `class VkLongPollTransport(Transport)`: собственный Long Poll-клиент на
    `requests` (GET `act=a_check&key&ts&wait=25`), `groups.getLongPollServer`
    через `vk_api.VkApi`; `server/key/ts` хранятся одной JSON-записью в kv
    (ключ `longpoll`) через колбэки `kv_get`/`kv_set`
    (конструктор: `VkLongPollTransport(cfg, kv_get, kv_set)`);
    `failed=1` → kv_set нового ts, ERROR-лог, продолжение; `failed=2/3` →
    перезапрос сервера; сетевые ошибки → экспоненциальная задержка 1..60 с.
    `send_text` — `messages.send` + `random_id=uuid4`, обработка кодов 6/9/901.
    `send_document` — `vk_api.VkUpload.document_message` (только загрузка)
    + финальный `messages.send` с `attachment` (библиотека сама не отправляет).
    `refresh_message_photos` — `messages.getById` с параметром `message_ids`
    (актуальный API). Хук `on_history_lost: Callable[[str], None] | None`
    (аддитивно, этап 2): вызывается при failed=1 — оркестратор шлёт алерт
    админам (FR-9).
- `transport/fake.py`: `FakeTransport(Transport)` для тестов
  (фактический API после этапа 1C): `queue` + `push(*msgs)` — очередь
  событий; `poll_failure: tuple[int, str | None] | None` — имитация ответа
  Long Poll (`(1, new_ts)` → kv_set нового ts и `[]`; `(2|3, None)` → сброс
  server/key и `[]`); `kv` + `kv_get`/`kv_set` — эмуляция kv-хранилища;
  `refresh_map: dict[int, list[PhotoAttachment]]` — что вернёт
  `refresh_message_photos`; `raise_on_send: Exception | None` — ошибка
  при отправке; `sent: list[SentRecord]` — журнал отправок
  (`SentRecord(kind 'text'|'document', user_vk_id, text, path, keyboard)`).
- `media/photos.py`:
  - `download_photo(url: str, dest: Path, *, fetch=None, alt_urls=()) -> Path`:
    `fetch(url) -> bytes` (по умолчанию requests, stream, таймаут, лимит 20 МБ);
    при неудаче пробует `alt_urls` по порядку (свежие ссылки даёт
    `transport.refresh_message_photos(message_id)` — строит их вызывающий код);
    все неудачи → `PhotoError("download_failed")`;
    данные < 10 КБ → `PhotoError("too_small")`; > 20 МБ → `PhotoError("too_large")`;
    не JPG/PNG по содержимому → `PhotoError("unsupported_format")`.
  - `is_supported_image(path: Path) -> bool` — Pillow (JPEG/PNG), при
    отсутствии Pillow — магические байты (`FFD8FF`, `89504E47`).
  - `save_draft(cfg, user_vk_id, idx, data: bytes) -> str` — путь
    `drafts/draft_<user>_<uuid8>_<idx>.<ext>` (относительный, `/`; uuid
    вместо ts — гарантированная уникальность).
  - `finalize_drafts(photos_dir: Path, rel_paths: list[str], report_id: int,
    report_date: date) -> list[str]` — перенос в `YYYY/MM/report_<id>_<n>.<ext>`.
  - `discard_drafts(photos_dir: Path, rel_paths: list[str]) -> None` — удалить,
    отсутствие не ошибка.
- Тесты: `tests/test_parse_event.py` (фикстурные JSON событий), `tests/test_photos.py`
  (download через injectable fetch: успех, 404+refresh, too_small/too_large,
  is_supported_image jpg/png/gif, finalize/discard на tmp_path).

## Этап 2 — интеграция (оркестратор)

Уточнения контрактов по итогам этапа (аддитивные): `coords_source` отчёта —
`'geo' | 'text' | 'geo_out' | 'text_out'` (суффикс `_out` = точка принята
с пометкой «вне зоны» по повтору, FR-4).

`core/router.py` (`handle_batch(ctx, msgs)` + `handle_message(ctx, msg)`),
`core/handlers.py` (обработчики состояний и команд, клавиатуры),
`export.py` (`export_csv(conn, out_path) -> Path`, `utf-8-sig`),
`main.py` (точка входа `python -m invasive_bot`),
`tests/test_handlers.py` (сквозные сценарии через FakeTransport),
`tests/test_export.py`, `README.md` (запуск, .env, smoke-чеклист).

## Этап 3 — ревью и тестирование

- Ревью 1A/1B/1C — три независимых агента-ревьюера параллельно (после этапа 1);
  ревью этапа 2 — отдельный агент. Формат находок: `P0..P3, файл:строка,
  суть, как чинить`. P0/P1 чинит оркестратор до этапа 2/финала.
- Тесты: `uv run --directory <vk-bot> pytest --cov=invasive_bot` — зелёные,
  покрытие ветвей ≥ 90% для `coords, fsm, handlers, storage` (спека §13).
- Smoke с реальным сообществом — вручную заказчиком по чеклисту README
  (нужен `VK_GROUP_TOKEN`).

## Порядок запуска бота (после реализации)

```
cd vk-bot
copy .env.example .env   # заполнить VK_GROUP_TOKEN, VK_GROUP_ID
uv run python -m invasive_bot
```

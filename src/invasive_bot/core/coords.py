"""Парсер и валидатор текстовых координат (спецификация FR-3, FR-4).

Только стандартная библиотека; чистые функции без I/O и побочных эффектов.

Формат входа: десятичные градусы — пара чисел, разделитель пары «;», «,»
или пробел(ы); десятичный знак «.» или «,»; буквы полушарий N/S/E/W
(регистр не важен) до или после числа, знак градуса «°» допустим.

Ключевое правило неоднозначности: если запятая встречается и как десятичный
знак, и как разделитель пары («55,7558, 37,6173») — разбор невозможен,
возвращается error_code="ambiguous".
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from invasive_bot.config import Config

__all__ = ["CoordParseResult", "parse_coordinates", "check_zone"]


@dataclass
class CoordParseResult:
    """Результат разбора строки с координатами.

    При успехе lat/lon заполнены, error_code равен None. При ошибке
    lat/lon равны None, а error_code — ключ словаря texts.ERRORS
    (empty, invalid_numbers, ambiguous, out_of_range, zero_point).
    """

    lat: float | None = None
    lon: float | None = None
    error_code: str | None = None


# Буквы полушарий: только латинские N/S/E/W, регистр не важен
_HEMISPHERES = frozenset("NSEW")
# Полушария, задающие отрицательное значение (юг, запад)
_NEGATIVE_HEMISPHERES = frozenset("SW")

# Любая буква Юникода; всё, кроме латинских N/S/E/W, — мусорный токен
_ANY_LETTER_RE = re.compile(r"[^\W\d_]")
# Латинские буквы полушарий — удаляются из текста перед разбором чисел
_HEMISPHERE_RE = re.compile(r"[NSEWnsew]")

# Число с точкой в роли десятичного знака: 55, -55.7558, +37
_DOT_NUMBER_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")
# Число с запятой в роли десятичного знака: 59,93
_COMMA_NUMBER_RE = re.compile(r"[-+]?\d+(?:,\d+)?")

# Запятая между цифрами — кандидат на десятичный знак
_DECIMAL_COMMA_RE = re.compile(r"\d,\d")

# Порядок ошибок (спецификация FR-3/FR-4): пустой текст → нечисловой ввод
# или неоднозначность → выход за диапазон → нулевая точка
_LAT_MIN, _LAT_MAX = -90.0, 90.0
_LON_MIN, _LON_MAX = -180.0, 180.0


def _error(code: str) -> CoordParseResult:
    """Собирает результат с ошибкой (координаты не заполнены)."""
    return CoordParseResult(error_code=code)


def _extract_pair(
    core: str, number_re: re.Pattern[str], sep_chars: str
) -> list[float] | None:
    """Ищет в «числовом ядре» ровно два числа при заданной трактовке разделителей.

    Args:
        core: текст без букв полушарий и знаков градуса.
        number_re: регулярное выражение одного числа (точка или запятая
            в роли десятичного знака).
        sep_chars: допустимые символы между числами помимо пробельных.

    Returns:
        [широта, долгота] как float или None, если чисел не два либо
        между ними встречаются недопустимые символы.
    """
    matches = list(number_re.finditer(core))
    if len(matches) != 2:
        return None

    first, second = matches
    residue = (
        core[: first.start()]
        + core[first.end() : second.start()]
        + core[second.end() :]
    )
    if any(not ch.isspace() and ch not in sep_chars for ch in residue):
        return None

    # Запятая как десятичный знак приводится к точке для float()
    return [float(m.group(0).replace(",", ".")) for m in matches]


def parse_coordinates(text: str) -> CoordParseResult:
    """Разбирает строку с координатами в десятичных градусах (FR-3/FR-4).

    Поддерживаемые форматы: «55.7558, 37.6173», «55.7558 37.6173»,
    «59,93 30,33» (десятичные запятые), «-55.7558, -37.6173»,
    «N55.7558 E37.6173», «55.7558° S 37.6173° W». S/W делают значение
    отрицательным; явный знак «-» тоже допустим.

    Порядок проверки ошибок: empty → invalid_numbers/ambiguous →
    out_of_range (границы включительно) → zero_point.

    Args:
        text: пользовательская строка с координатами.

    Returns:
        CoordParseResult с lat/lon при успехе или с error_code —
        ключом texts.ERRORS при ошибке.
    """
    if not text or not text.strip():
        return _error("empty")

    # Нормализация: неразрывный пробел → обычный, «°» неинформативен
    cleaned = text.replace("\u00a0", " ").strip().replace("°", "")

    # Мусорные токены: любая буква, кроме латинских N/S/E/W («привет», «abc»)
    hemispheres: list[str] = []
    for match in _ANY_LETTER_RE.finditer(cleaned):
        letter = match.group(0).upper()
        if letter not in _HEMISPHERES:
            return _error("invalid_numbers")
        hemispheres.append(letter)

    # «Числовое ядро»: буквы полушарий убраны, пары «буква+число»
    # сопоставляются по порядку следования
    core = _HEMISPHERE_RE.sub("", cleaned)

    # Запятая между цифрами — кандидат на десятичный знак
    decimal_commas = {m.start() + 1 for m in _DECIMAL_COMMA_RE.finditer(core)}

    # Трактовка 1: десятичный знак — точка; разделители пары — «,», «;», пробел
    values_dot = _extract_pair(core, _DOT_NUMBER_RE, ",;")
    # Трактовка 2: десятичный знак — запятая; разделители пары — «;», пробел
    values_comma = _extract_pair(core, _COMMA_NUMBER_RE, ";")

    if values_dot is not None and values_comma is not None:
        if values_dot != values_comma:
            # Защита от расхождений трактовок при будущих правках регулярок:
            # сейчас обе успешные трактовки совпадают по построению
            return _error("ambiguous")
        values = values_dot
    elif values_dot is not None:
        values = values_dot
    elif values_comma is not None:
        values = values_comma
    elif decimal_commas:
        # Ни одна трактовка не сработала, но есть запятая-кандидат на
        # десятичный знак: её роль (знак или разделитель) неопределима,
        # например «55,7558, 37,6173» или «55,7558,37,6173»
        return _error("ambiguous")
    else:
        return _error("invalid_numbers")

    lat, lon = values

    # Буквы полушарий есть, но обоих чисел не нашлось — ввод невалиден
    if len(hemispheres) > 2:
        return _error("invalid_numbers")

    # S/W задают отрицательное значение; N/E значение не меняют
    for idx, hemisphere in enumerate(hemispheres):
        if hemisphere in _NEGATIVE_HEMISPHERES:
            if idx == 0:
                lat = -abs(lat)
            else:
                lon = -abs(lon)

    # Диапазоны: границы включительно (±90, ±180 допустимы)
    if not (_LAT_MIN <= lat <= _LAT_MAX and _LON_MIN <= lon <= _LON_MAX):
        return _error("out_of_range")

    # Точка (0, 0) — «координаты не выбраны»
    if lat == 0.0 and lon == 0.0:
        return _error("zero_point")

    return CoordParseResult(lat=lat, lon=lon)


def check_zone(lat: float, lon: float, cfg: Config) -> bool:
    """Проверяет попадание точки в прямоугольную зону проекта (FR-4).

    Зона задаётся в конфиге; по умолчанию — Россия
    (lat 41…82, lon 19…190: восточная долгота допускает максимум 190 > 180).
    Границы зоны включаются в зону.

    Args:
        lat: широта.
        lon: долгота.
        cfg: конфигурация с zone_min_lat/zone_max_lat/zone_min_lon/zone_max_lon.

    Returns:
        True, если zone_min_lat <= lat <= zone_max_lat и
        zone_min_lon <= lon <= zone_max_lon.
    """
    return (
        cfg.zone_min_lat <= lat <= cfg.zone_max_lat
        and cfg.zone_min_lon <= lon <= cfg.zone_max_lon
    )

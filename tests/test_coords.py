"""Тесты парсера и валидатора координат (спецификация FR-3/FR-4)."""

from __future__ import annotations

import pytest

from invasive_bot.config import Config
from invasive_bot.core.coords import CoordParseResult, check_zone, parse_coordinates
from invasive_bot.texts import ERRORS


@pytest.mark.parametrize(
    ("text", "lat", "lon"),
    [
        # Десятичная точка, разные разделители пары
        ("55.7558, 37.6173", 55.7558, 37.6173),
        ("55.7558,37.6173", 55.7558, 37.6173),
        ("55.7558 37.6173", 55.7558, 37.6173),
        ("55.7558   37.6173", 55.7558, 37.6173),
        (" 55.7558 ;  37.6173 ", 55.7558, 37.6173),
        ("55.7558;37.6173", 55.7558, 37.6173),
        # Десятичные запятые, разделитель — пробел или «;» (русская локаль)
        ("59,93 30,33", 59.93, 30.33),
        ("59,93;30,33", 59.93, 30.33),
        # Явные знаки
        ("-55.7558, -37.6173", -55.7558, -37.6173),
        ("+55.7558, +37.6173", 55.7558, 37.6173),
        # Целые градусы
        ("55 37", 55.0, 37.0),
        # Запятая — единственный возможный разделитель пары:
        # прочтение «одно число 55,76» парой координат не является
        ("55.7,6", 55.7, 6.0),
        # Границы диапазонов включительно
        ("90, 180", 90.0, 180.0),
        ("-90, -180", -90.0, -180.0),
        # Нулевая широта с ненулевой долготой валидна
        ("0, 37.6", 0.0, 37.6),
        # Буквы полушарий: до числа, после числа, регистр не важен
        ("N55.7558 E37.6173", 55.7558, 37.6173),
        ("n55.7558 e37.6173", 55.7558, 37.6173),
        ("55.7558° N, 37.6173° E", 55.7558, 37.6173),
        ("N55.7558°,E37.6173°", 55.7558, 37.6173),
        # S/W делают значение отрицательным
        ("55.7558° S 37.6173° W", -55.7558, -37.6173),
        ("S55.7558 W37.6173", -55.7558, -37.6173),
        ("55.7558 N 37.6173 W", 55.7558, -37.6173),
    ],
)
def test_parse_ok(text: str, lat: float, lon: float) -> None:
    """Разбираемые форматы дают точные значения широты и долготы."""
    result = parse_coordinates(text)
    assert result == CoordParseResult(lat=lat, lon=lon)
    assert result.error_code is None
    assert result.lat == lat  # точное сравнение float (одинаковый литерал)
    assert result.lon == lon


@pytest.mark.parametrize(
    ("text", "code"),
    [
        # Пустой ввод
        ("", "empty"),
        ("   ", "empty"),
        ("\t\n ", "empty"),
        # Нет двух чисел / мусорные токены
        ("привет", "invalid_numbers"),
        ("55.7558", "invalid_numbers"),
        ("55.7558, abc", "invalid_numbers"),
        ("55.7558 37.6173 12", "invalid_numbers"),
        ("55.7.5, 37", "invalid_numbers"),
        ("N55.7558", "invalid_numbers"),
        ("N55.7558 E37.6173 W", "invalid_numbers"),  # три буквы на два числа
        # Неоднозначный формат: запятая и десятичный знак, и разделитель пары
        ("55,7558, 37,6173", "ambiguous"),
        ("55,7558,37,6173", "ambiguous"),
        ("55,7558,37.6173", "ambiguous"),
        ("59,93, 30,33", "ambiguous"),
        # Широта вне [-90, 90]
        ("91, 37.6173", "out_of_range"),
        ("90.000001, 0", "out_of_range"),
        ("-90.5, 0", "out_of_range"),
        # Долгота вне [-180, 180]
        ("55.7558, 181", "out_of_range"),
        ("55.7558, 180.5", "out_of_range"),
        ("-55.7558, -180.5", "out_of_range"),
        # Точка (0, 0) — «координаты не выбраны»
        ("0, 0", "zero_point"),
        ("0.0, 0.0", "zero_point"),
        ("0, -0", "zero_point"),
    ],
)
def test_parse_errors(text: str, code: str) -> None:
    """Ошибки дают error_code — ключ texts.ERRORS и пустые координаты."""
    result = parse_coordinates(text)
    assert result.error_code == code
    assert code in ERRORS  # ключ ошибки существует в текстах бота
    assert result.lat is None
    assert result.lon is None


def test_error_codes_covered() -> None:
    """Все ключи ERRORS из контракта воспроизводятся парсером."""
    reproduced = {
        parse_coordinates(sample).error_code
        for sample in ("", "привет", "55,7558, 37,6173", "91, 0", "0, 0")
    }
    assert {"empty", "invalid_numbers", "ambiguous", "out_of_range", "zero_point"} <= (
        reproduced
    )


# --- check_zone: зона проекта по умолчанию lat 41…82, lon 19…190 ----------


def test_check_zone_inside(cfg: Config) -> None:
    """Точка в Санкт-Петербурге внутри зоны проекта."""
    assert check_zone(59.93, 30.33, cfg) is True


def test_check_zone_outside_lat(cfg: Config) -> None:
    """Широта ниже зоны — точка вне зоны."""
    assert check_zone(10.0, 30.0, cfg) is False


def test_check_zone_outside_lon(cfg: Config) -> None:
    """Долгота вне зоны (Гринвич) — точка вне зоны."""
    assert check_zone(60.0, 0.0, cfg) is False


def test_check_zone_boundaries(cfg: Config) -> None:
    """Границы зоны включаются в зону; шаг за границу — вне зоны."""
    assert check_zone(41.0, 19.0, cfg) is True  # левый нижний угол
    assert check_zone(82.0, 190.0, cfg) is True  # правый верхний угол
    assert check_zone(40.999, 19.0, cfg) is False
    assert check_zone(82.1, 30.0, cfg) is False
    assert check_zone(59.93, 190.1, cfg) is False


@pytest.mark.parametrize(
    ("lat", "lon", "expected"),
    [
        (55.0, 25.0, True),   # внутри нестандартной зоны
        (49.9, 25.0, False),  # шаг за нижнюю границу широты
        (50.1, 25.0, True),   # чуть выше нижней границы
        (55.0, 19.9, False),  # за нижней границей долготы
        (60.1, 30.1, False),  # за верхними границами
        (50.0, 20.0, True),   # угловая точка
    ],
)
def test_check_zone_reads_config_fields(lat: float, lon: float, expected: bool) -> None:
    """Зона берётся из полей Config (нестандартные значения, P2 ревью 1B)."""
    custom = Config(
        vk_group_token="t",
        vk_group_id=1,
        zone_min_lat=50.0,
        zone_max_lat=60.0,
        zone_min_lon=20.0,
        zone_max_lon=30.0,
    )
    assert check_zone(lat, lon, custom) is expected

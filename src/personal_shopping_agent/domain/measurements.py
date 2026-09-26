"""Declared specification measurement catalog shared by intake, normalization, and scoring.

Only exact declared aliases and units are recognized; nothing is inferred from context.
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal

_MEASUREMENT_PATTERN = re.compile(
    r"^(?P<number>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*(?P<unit>[^\d\s].*?)$"
)


@dataclass(frozen=True, slots=True)
class MeasurementDefinition:
    """One canonical field, its aliases, base unit, and exact conversion factors."""

    canonical_key: str
    aliases: frozenset[str]
    canonical_unit: str
    unit_factors: Mapping[str, Decimal]
    extractor: Callable[[str], Decimal | None] | None = None


def specification_key_token(value: str) -> str:
    """Fold case, underscores, and whitespace so equivalent keys compare equal."""

    return " ".join(value.casefold().replace("_", " ").split())


def _unit_token(value: str) -> str:
    return "".join(value.casefold().split())


_REFRESH_RATE = re.compile(r"(\d{2,4}(?:\.\d+)?)\s*(?:hz|赫兹)", re.IGNORECASE)
_PIXEL_GRID = re.compile(r"(\d{3,4})\s*[x\u00d7*\uff0a]\s*(\d{3,4})", re.IGNORECASE)
_HDMI_VERSION = re.compile(r"hdmi\s*(\d\.\d)", re.IGNORECASE)
# Marketing labels as used on Chinese monitor listings; each maps to one declared line count.
_RESOLUTION_LABELS = (
    (re.compile(r"(?<![\d.])(?:4k|uhd|2160p)(?![a-z])", re.IGNORECASE), Decimal("2160")),
    (re.compile(r"(?<![\d.])(?:2k|qhd|1440p)(?![a-z])", re.IGNORECASE), Decimal("1440")),
    (re.compile(r"(?<![\d.])(?:fhd|1080p)(?![a-z])", re.IGNORECASE), Decimal("1080")),
)


def plain_decimal(value: Decimal) -> Decimal:
    """Drop trailing zeros without switching integral values to exponent notation."""

    return value.quantize(Decimal(1)) if value == value.to_integral_value() else value.normalize()


def extract_refresh_rate(raw_value: str) -> Decimal | None:
    """Return the first declared refresh rate; the first value is the native rate on listings."""

    match = _REFRESH_RATE.search(raw_value)
    return plain_decimal(Decimal(match.group(1))) if match else None


def extract_vertical_resolution(raw_value: str) -> Decimal | None:
    """Return vertical lines from an explicit WxH grid, else from one declared label."""

    grid = _PIXEL_GRID.search(raw_value)
    if grid is not None:
        return Decimal(min(int(grid.group(1)), int(grid.group(2))))
    return next((lines for pattern, lines in _RESOLUTION_LABELS if pattern.search(raw_value)), None)


def extract_hdmi_version(raw_value: str) -> Decimal | None:
    """Return the highest explicitly declared HDMI version, or None when none is stated."""

    versions = [Decimal(value) for value in _HDMI_VERSION.findall(raw_value)]
    return max(versions) if versions else None


MEASUREMENT_DEFINITIONS = (
    MeasurementDefinition(
        canonical_key="battery_capacity",
        aliases=frozenset({"battery", "battery capacity", "电池", "电池容量"}),
        canonical_unit="mAh",
        unit_factors={
            "mah": Decimal("1"),
            "毫安时": Decimal("1"),
            "ah": Decimal("1000"),
            "安时": Decimal("1000"),
        },
    ),
    MeasurementDefinition(
        canonical_key="weight",
        aliases=frozenset({"weight", "机身重量", "重量"}),
        canonical_unit="g",
        unit_factors={
            "g": Decimal("1"),
            "gram": Decimal("1"),
            "grams": Decimal("1"),
            "克": Decimal("1"),
            "kg": Decimal("1000"),
            "公斤": Decimal("1000"),
            "千克": Decimal("1000"),
        },
    ),
    MeasurementDefinition(
        canonical_key="display_size",
        aliases=frozenset({"display size", "screen size", "屏幕尺寸", "尺寸"}),
        canonical_unit="inch",
        unit_factors={
            '"': Decimal("1"),
            "寸": Decimal("1"),
            "in": Decimal("1"),
            "inch": Decimal("1"),
            "inches": Decimal("1"),
            "英寸": Decimal("1"),
        },
    ),
    MeasurementDefinition(
        canonical_key="storage_capacity",
        aliases=frozenset({"rom", "storage", "storage capacity", "存储", "存储容量"}),
        canonical_unit="GB",
        unit_factors={
            "gb": Decimal("1"),
            "吉字节": Decimal("1"),
            "mb": Decimal("0.0009765625"),
            "tb": Decimal("1024"),
        },
    ),
    MeasurementDefinition(
        canonical_key="memory_capacity",
        aliases=frozenset({"memory", "ram", "内存", "运行内存"}),
        canonical_unit="GB",
        unit_factors={
            "gb": Decimal("1"),
            "吉字节": Decimal("1"),
            "mb": Decimal("0.0009765625"),
            "tb": Decimal("1024"),
        },
    ),
    MeasurementDefinition(
        canonical_key="chip_performance",
        aliases=frozenset({"chip performance", "芯片性能"}),
        canonical_unit="SOCPK",
        unit_factors={"socpk": Decimal("1")},
    ),
    MeasurementDefinition(
        canonical_key="refresh_rate",
        aliases=frozenset(
            {"refresh rate", "刷新率", "最高刷新率", "原生刷新率", "屏幕刷新率", "刷新频率"}
        ),
        canonical_unit="Hz",
        unit_factors={"hz": Decimal("1"), "赫兹": Decimal("1")},
        extractor=extract_refresh_rate,
    ),
    MeasurementDefinition(
        canonical_key="vertical_resolution",
        aliases=frozenset(
            {"resolution", "分辨率", "最佳分辨率", "最大分辨率", "物理分辨率", "屏幕分辨率"}
        ),
        canonical_unit="p",
        unit_factors={"p": Decimal("1")},
        extractor=extract_vertical_resolution,
    ),
    MeasurementDefinition(
        canonical_key="hdmi_version",
        aliases=frozenset({"hdmi", "hdmi版本", "hdmi接口", "接口", "视频接口", "接口类型"}),
        canonical_unit="version",
        unit_factors={"version": Decimal("1")},
        extractor=extract_hdmi_version,
    ),
)

_DEFINITIONS_BY_ALIAS = {
    specification_key_token(alias): definition
    for definition in MEASUREMENT_DEFINITIONS
    for alias in definition.aliases
}

_DEFINITIONS_BY_CANONICAL_KEY = {
    specification_key_token(definition.canonical_key): definition
    for definition in MEASUREMENT_DEFINITIONS
}


def measurement_definition(field_path: str) -> MeasurementDefinition | None:
    """Resolve only exact declared aliases from one specification evidence path."""

    prefix = "specifications."
    if not field_path.startswith(prefix):
        return None
    return _DEFINITIONS_BY_ALIAS.get(specification_key_token(field_path.removeprefix(prefix)))


def measurement_for_criterion_key(key: str) -> MeasurementDefinition | None:
    """Resolve a criterion key by its exact canonical key or a declared alias."""

    token = specification_key_token(key)
    return _DEFINITIONS_BY_CANONICAL_KEY.get(token) or _DEFINITIONS_BY_ALIAS.get(token)


def is_declared_unit(definition: MeasurementDefinition, unit: str) -> bool:
    """Return whether a user-supplied unit is a declared unit for the definition."""

    return _unit_token(unit) in definition.unit_factors


def normalize_measurement(raw_value: str, definition: MeasurementDefinition) -> Decimal | None:
    """Convert one complete number/unit expression without guessing omitted units."""

    if definition.extractor is not None:
        return definition.extractor(raw_value)
    match = _MEASUREMENT_PATTERN.fullmatch(raw_value.strip())
    if match is None:
        return None
    factor = definition.unit_factors.get(_unit_token(match.group("unit")))
    if factor is None:
        return None
    value = Decimal(match.group("number").replace(",", ""))
    return (value * factor).normalize()

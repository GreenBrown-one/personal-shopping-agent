"""HDMI link capacity versus the bandwidth a video mode needs (VESA CVT-R2 timing).

Timing follows CVT reduced blanking v2: 80 pixels of horizontal blanking and at least 460 us of
vertical blanking per frame. HDMI 2.0 and earlier (TMDS) are limited by a 600 MHz pixel clock for
8-bit RGB; HDMI 2.1 FRL carries 16b/18b-coded data at the stated link rate. Compression (DSC) is
not assumed, because neither side advertises it on a shopping page.
"""

# ruff: noqa: RUF001 -- Chinese report copy intentionally uses full-width punctuation.

import math
import re
from dataclasses import dataclass
from enum import StrEnum

H_BLANK_PIXELS = 80
MIN_V_BLANK_SECONDS = 460e-6
TMDS_MAX_PIXEL_CLOCK_HZ = 600e6
FRL_CODING_EFFICIENCY = 16 / 18


class HdmiLink(StrEnum):
    """A source or display HDMI link capability, from slowest to fastest."""

    TMDS = "hdmi2.0"
    FRL24 = "frl24"
    FRL32 = "frl32"
    FRL40 = "frl40"
    FRL48 = "frl48"


_FRL_GBPS = {
    HdmiLink.FRL24: 24,
    HdmiLink.FRL32: 32,
    HdmiLink.FRL40: 40,
    HdmiLink.FRL48: 48,
}
_ORDER = tuple(HdmiLink)


class HdmiClaim(StrEnum):
    """What a listing states about its HDMI port."""

    FULL_21 = "full_hdmi_2.1"  # "满血 HDMI 2.1" or an explicit 48 Gbps
    BARE_21 = "hdmi_2.1_bandwidth_unstated"
    HDMI_20 = "hdmi_2.0"
    UNKNOWN = "unknown"


_FULL_21 = re.compile(r"满血\s*hdmi\s*2\.1|hdmi\s*2\.1[^,，;；]{0,12}48\s*gbps", re.IGNORECASE)
_HDMI_21 = re.compile(r"hdmi\s*2\.1", re.IGNORECASE)
_HDMI_20 = re.compile(r"hdmi\s*2\.0", re.IGNORECASE)


def classify_hdmi_claim(text: str) -> HdmiClaim:
    """Classify only explicit statements; silence is unknown."""

    if _FULL_21.search(text):
        return HdmiClaim.FULL_21
    if _HDMI_21.search(text):
        return HdmiClaim.BARE_21
    if _HDMI_20.search(text):
        return HdmiClaim.HDMI_20
    return HdmiClaim.UNKNOWN


def pixel_clock_hz(width: int, height: int, refresh_hz: int) -> float:
    """Pixel clock for a CVT-R2 mode."""

    blank_lines = math.ceil(
        MIN_V_BLANK_SECONDS * refresh_hz * height / (1 - MIN_V_BLANK_SECONDS * refresh_hz)
    )
    return (width + H_BLANK_PIXELS) * (height + blank_lines) * refresh_hz


def data_rate_gbps(width: int, height: int, refresh_hz: int, bits_per_channel: int = 8) -> float:
    """Uncompressed RGB payload rate in Gbit/s."""

    return pixel_clock_hz(width, height, refresh_hz) * 3 * bits_per_channel / 1e9


def link_supports(
    link: HdmiLink, width: int, height: int, refresh_hz: int, bits_per_channel: int = 8
) -> bool:
    """Whether the link carries the mode without compression."""

    if link is HdmiLink.TMDS:
        # TMDS scales the clock with colour depth: 10-bit needs 1.25x the character rate.
        return pixel_clock_hz(width, height, refresh_hz) * bits_per_channel / 8 <= (
            TMDS_MAX_PIXEL_CLOCK_HZ
        )
    capacity = _FRL_GBPS[link] * FRL_CODING_EFFICIENCY
    return data_rate_gbps(width, height, refresh_hz, bits_per_channel) <= capacity


def max_refresh(
    link: HdmiLink, width: int, height: int, *, ceiling: int, bits_per_channel: int = 8
) -> int:
    """Highest whole refresh rate up to ``ceiling`` the link carries (0 when none)."""

    return next(
        (
            hz
            for hz in range(ceiling, 0, -1)
            if link_supports(link, width, height, hz, bits_per_channel)
        ),
        0,
    )


def slower(first: HdmiLink, second: HdmiLink) -> HdmiLink:
    """The effective link is limited by the slower end."""

    return min(first, second, key=_ORDER.index)


@dataclass(frozen=True, slots=True)
class HdmiRefreshRange:
    """Refresh rate reachable over HDMI: guaranteed lower bound and best case."""

    lowest: int
    highest: int
    source_known: bool


def hdmi_refresh_range(
    claim: HdmiClaim,
    native_refresh: int,
    width: int,
    height: int,
    source: HdmiLink | None,
) -> HdmiRefreshRange | None:
    """Reachable refresh over HDMI for a display claim and an optional source capability."""

    if claim is HdmiClaim.UNKNOWN:
        return None
    best_source = source or HdmiLink.FRL48
    tmds = max_refresh(HdmiLink.TMDS, width, height, ceiling=native_refresh)
    if claim is HdmiClaim.HDMI_20:
        return HdmiRefreshRange(tmds, tmds, source is not None)
    full = max_refresh(slower(HdmiLink.FRL48, best_source), width, height, ceiling=native_refresh)
    # A bare "HDMI 2.1" may be a TMDS-only port; an unknown source may be HDMI 2.0.
    lowest = full if claim is HdmiClaim.FULL_21 and source is not None else min(tmds, full)
    return HdmiRefreshRange(lowest, full, source is not None)

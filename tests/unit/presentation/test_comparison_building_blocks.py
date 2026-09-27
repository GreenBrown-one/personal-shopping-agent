"""HDMI bandwidth, market-value regression, and brand background lookups."""

# ruff: noqa: RUF001 -- Chinese brand names intentionally use full-width punctuation.

import pytest

from personal_shopping_agent.presentation.brands import brand_background
from personal_shopping_agent.presentation.connectivity import (
    HdmiClaim,
    HdmiLink,
    classify_hdmi_claim,
    data_rate_gbps,
    hdmi_refresh_range,
    link_supports,
    max_refresh,
    slower,
)
from personal_shopping_agent.presentation.market_value import (
    MarketObservation,
    fit_market_model,
)


@pytest.mark.parametrize(
    ("text", "claim"),
    [
        ("KTC 满血HDMI2.1 显示器", HdmiClaim.FULL_21),
        ("HDMI 2.1 (48Gbps) x2", HdmiClaim.FULL_21),
        ("HDMI2.1/DP双接口", HdmiClaim.BARE_21),
        ("2 x HDMI 2.0", HdmiClaim.HDMI_20),
        ("HDMI DP 音频输出", HdmiClaim.UNKNOWN),
    ],
)
def test_hdmi_claims_are_read_only_from_explicit_text(text: str, claim: HdmiClaim) -> None:
    assert classify_hdmi_claim(text) is claim


def test_cvt_r2_bandwidth_matches_the_published_table() -> None:
    assert round(data_rate_gbps(2560, 1440, 300), 1) == 31.8
    assert round(data_rate_gbps(2560, 1440, 240, 10), 1) == 30.8
    assert link_supports(HdmiLink.TMDS, 2560, 1440, 144)
    assert not link_supports(HdmiLink.TMDS, 2560, 1440, 165)
    assert not link_supports(HdmiLink.TMDS, 2560, 1440, 144, bits_per_channel=10)
    assert link_supports(HdmiLink.FRL40, 2560, 1440, 300)
    assert not link_supports(HdmiLink.FRL32, 2560, 1440, 300)
    assert max_refresh(HdmiLink.TMDS, 2560, 1440, ceiling=320) == 147
    assert max_refresh(HdmiLink.FRL24, 2560, 1440, ceiling=0) == 0
    assert slower(HdmiLink.FRL48, HdmiLink.FRL32) is HdmiLink.FRL32


def test_hdmi_refresh_range_depends_on_claim_and_source() -> None:
    def span(claim: HdmiClaim, source: HdmiLink | None) -> tuple[int, int, bool] | None:
        result = hdmi_refresh_range(claim, 300, 2560, 1440, source)
        return None if result is None else (result.lowest, result.highest, result.source_known)

    assert span(HdmiClaim.UNKNOWN, None) is None
    assert span(HdmiClaim.HDMI_20, HdmiLink.FRL48) == (147, 147, True)
    assert span(HdmiClaim.FULL_21, None) == (147, 300, False)
    assert span(HdmiClaim.FULL_21, HdmiLink.FRL48) == (300, 300, True)
    assert span(HdmiClaim.FULL_21, HdmiLink.FRL32) == (272, 272, True)
    assert span(HdmiClaim.BARE_21, HdmiLink.FRL48) == (147, 300, True)
    assert span(HdmiClaim.FULL_21, HdmiLink.TMDS) == (147, 147, True)


def observations(*, mini: bool = True, vary: bool = True) -> list[MarketObservation]:
    rows: list[MarketObservation] = []
    for index in range(10):
        refresh = 200 + (index * 20 if vary else 0)
        is_mini = mini and index % 3 == 0
        rows.append(
            MarketObservation(
                price=100 + 4 * refresh + (200 if is_mini else 0) + (5 if index % 2 else -5),
                refresh_hz=refresh,
                mini_led=is_mini,
            )
        )
    return rows


def test_market_model_recovers_feature_prices() -> None:
    model = fit_market_model(observations())

    assert model is not None and model.mini_led_identified
    intercept, per_hz, mini = model.coefficients
    assert abs(per_hz - 4) < 0.1
    assert abs(mini - 200) < 10
    assert model.observations == 10
    assert abs(model.residual_sd - 5) < 1
    assert all(error >= 0 for error in model.standard_errors)
    assert abs(model.estimate(300, False) - (intercept + per_hz * 300)) < 1e-6


def test_market_model_without_mini_led_or_variation() -> None:
    reduced = fit_market_model(observations(mini=False))

    assert reduced is not None and not reduced.mini_led_identified
    assert reduced.coefficients[2] == 0.0
    assert fit_market_model(observations(mini=False, vary=False)) is None
    assert fit_market_model(observations()[:7]) is None


def test_brand_background_matches_declared_brand_then_title() -> None:
    by_brand = brand_background("飞利浦（PHILIPS）", "EVNIA 显示器")
    by_title = brand_background(None, "KOORUI科睿24.5英寸")

    assert by_brand is not None and "冠捷" in by_brand.company
    assert by_title is not None and by_title.company == "惠科股份"
    assert brand_background("宏碁（acer）", "宏碁 暗影骑士") is None

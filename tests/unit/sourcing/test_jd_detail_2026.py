"""2026 JD item layout: fixture-driven parsing, no live site contacted."""

# ruff: noqa: RUF001 -- Chinese page and report text intentionally uses full-width punctuation.

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import HttpUrl

from personal_shopping_agent.domain import StoreType
from personal_shopping_agent.sourcing import PlatformCandidate, PlatformDetailParseError
from personal_shopping_agent.sourcing.platforms import JDDetailAdapter, jd_detail_2026
from personal_shopping_agent.sourcing.platforms.jd_detail_2026 import (
    is_jd_2026_detail,
    parse_jd_2026_detail,
)

NOW = datetime(2026, 9, 26, 20, 0, tzinfo=UTC)
SKU = "100251226863"
FIXTURE = Path(__file__).parents[2] / "fixtures" / "jd" / "product_detail_2026.html"
HTML = FIXTURE.read_text(encoding="utf-8")


class Page:
    def __init__(self, html: str = HTML) -> None:
        self.final_url = HttpUrl(f"https://item.jd.com/{SKU}.html")
        self.html = html
        self.captured_at = NOW


def candidate() -> PlatformCandidate:
    return PlatformCandidate(
        platform="jd",
        external_id=SKU,
        title="KTC 大师25M3",
        product_url=HttpUrl(f"https://item.jd.com/{SKU}.html"),
    )


def test_2026_layout_is_detected_and_read_through_translation_wrappers() -> None:
    parsed = parse_jd_2026_detail(HTML)

    assert is_jd_2026_detail(HTML)
    assert parsed.title is not None and parsed.title.startswith("KTC24.5英寸2K 320Hz")
    assert parsed.seller == "KTC京东自营旗舰店"
    assert parsed.region == "甘肃兰州市榆中县"
    assert (parsed.displayed_price, parsed.price_label, parsed.list_price) == (
        "1195.2",
        "政府补贴价",
        "¥1333",
    )
    assert parsed.specifications == (
        ("型号", "大师25M3"),
        ("分辨率", "2560*1440"),
        ("屏幕刷新率", "300赫兹"),
        ("接口", "HDMI DP"),
        ("品牌", "KTC"),
        ("屏幕尺寸", "24.5英寸"),
        ("支架底座", "旋转升降"),
        ("产地", "广东深圳市"),
    )
    assert [(v.value, v.selected, v.out_of_stock) for v in parsed.variants] == [
        ('23.8" 2K 180Hz 10bit', False, True),
        ('24.5" 320Hz 升降旋转 硬件护眼', True, False),
    ]


def test_adapter_maps_2026_page_with_subsidy_as_final_price() -> None:
    detail = JDDetailAdapter().parse_detail(candidate(), Page())
    coupon = JDDetailAdapter().parse_detail(candidate(), Page(HTML.replace("政府补贴价", "券后价")))

    assert coupon.conditional_price == Decimal("1195.2") and coupon.displayed_price is None

    assert detail.title.endswith("大师25M3 黑")
    assert (detail.brand, detail.model) == ("KTC", "大师25M3")
    assert detail.store_type is StoreType.PLATFORM_SELF_OPERATED
    assert detail.displayed_price == Decimal("1195.2")
    assert detail.conditional_price is None
    assert detail.list_price == Decimal("1333")
    assert detail.promotion_conditions == ("政府补贴价",)
    assert detail.selected_variant == '颜色/屏幕尺寸:24.5" 320Hz 升降旋转 硬件护眼'
    assert detail.in_stock is None
    assert detail.variant_options == ()
    assert {(s.key, s.raw_value) for s in detail.specifications} >= {
        ("屏幕刷新率", "300赫兹"),
        ("接口", "HDMI DP"),
    }


def test_adapter_2026_unlabelled_price_is_displayed_and_lack_means_out_of_stock() -> None:
    html = (
        HTML.replace(
            '<span class="product-price--activity-item product-price--activity-item'
            '--tag">政府补贴价</span>',
            "",
        )
        .replace("specification-item-sku--selected", "")
        .replace(
            "specification-item-sku has-image specification-item-sku--lack",
            "specification-item-sku has-image specification-item-sku--lack "
            "specification-item-sku--selected",
        )
        .replace('<span class="product-price--gray-line-through">¥1333</span>', "")
        .replace("型号", "认证型号")
    )

    detail = JDDetailAdapter().parse_detail(candidate(), Page(html))

    assert detail.displayed_price == Decimal("1195.2")
    assert detail.conditional_price is None and detail.list_price is None
    assert detail.promotion_conditions == ()
    assert detail.model == "大师25M3"
    assert (detail.stock_status, detail.in_stock) == ("无货", False)


def test_adapter_2026_minimal_page_keeps_unknowns_missing() -> None:
    html = '<div class="sku-title"><span class="sku-title-name">仅标题</span></div>该商品已下柜'

    detail = JDDetailAdapter().parse_detail(candidate(), Page(html))

    assert (detail.brand, detail.model, detail.seller_name, detail.region) == (
        None,
        None,
        None,
        None,
    )
    assert detail.selected_variant is None
    assert detail.is_off_shelf and detail.in_stock is False
    assert detail.displayed_price is None and detail.specifications == ()


def test_adapter_2026_requires_a_title() -> None:
    html = '<div class="sku-title"><span class="sku-title-name"> </span></div>'

    with pytest.raises(PlatformDetailParseError) as error:
        JDDetailAdapter().parse_detail(candidate(), Page(html))
    assert error.value.code == "detail_title_missing"


def test_2026_parser_bounds_element_count(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jd_detail_2026, "MAXIMUM_NODES", 3)

    with pytest.raises(ValueError, match="too many elements"):
        parse_jd_2026_detail("<div><div><div><div></div></div></div></div>")


def test_2026_parser_ignores_unmatched_end_tags_and_void_tags_in_skipped_blocks() -> None:
    parsed = parse_jd_2026_detail(
        "</section><noscript><br>x</noscript><span class='sku-title-name'>A</span></div>"
        "<div class='attribute'><div class='item'><div class='label'>无值</div></div></div>"
    )

    assert parsed.title == "A"
    assert parsed.specifications == ()


def test_adapter_2026_sold_out_notice_means_out_of_stock() -> None:
    html = HTML.replace("23:00前付款，预计明天送达", "此商品暂时售完")

    detail = JDDetailAdapter().parse_detail(candidate(), Page(html))

    assert (detail.stock_status, detail.in_stock) == ("无货 暂时售完", False)

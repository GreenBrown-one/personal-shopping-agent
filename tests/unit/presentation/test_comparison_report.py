"""Comparison assembly and Markdown rendering from sourced facts."""

# ruff: noqa: RUF001 -- Chinese report copy intentionally uses full-width punctuation.

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import HttpUrl

from personal_shopping_agent.domain import (
    Budget,
    Money,
    ShoppingCriterion,
    ShoppingRequest,
    StoreType,
)
from personal_shopping_agent.presentation.comparison import (
    FactSource,
    HdmiVerdict,
    build_comparison,
    market_sample,
)
from personal_shopping_agent.presentation.comparison_report import render_comparison_markdown
from personal_shopping_agent.presentation.connectivity import HdmiClaim, HdmiLink
from personal_shopping_agent.sourcing import (
    PlatformCandidate,
    PlatformProductDetail,
    PlatformSearchResult,
    PlatformSpecificationObservation,
)
from personal_shopping_agent.sourcing.recall import screen_candidates

NOW = datetime(2026, 9, 26, 20, 0, tzinfo=UTC)


def request(*, refresh: bool = True) -> ShoppingRequest:
    criteria = [
        ShoppingCriterion(
            key="vertical_resolution",
            hard_requirement=True,
            minimum=Decimal("1440"),
            maximum=Decimal("1440"),
            unit="p",
        )
    ]
    if refresh:
        criteria.append(
            ShoppingCriterion(
                key="refresh_rate", hard_requirement=True, minimum=Decimal("201"), unit="Hz"
            )
        )
    return ShoppingRequest(
        query="24寸 2K 高刷 | 显示器",
        category="显示器",
        budget=Budget(
            maximum=Money(amount=Decimal("1000")), stretch_maximum=Money(amount=Decimal("1300"))
        ),
        criteria=tuple(criteria),
    )


def listing(
    sku: str, title: str, price: str | None, seller: str | None = None
) -> PlatformCandidate:
    return PlatformCandidate(
        platform="jd",
        external_id=sku,
        title=title,
        product_url=HttpUrl(f"https://item.jd.com/{sku}.html"),
        displayed_price=None if price is None else Decimal(price),
        seller_name=seller,
    )


def detail(sku: str, title: str, specs: dict[str, str], **fields: object) -> PlatformProductDetail:
    values: dict[str, object] = {
        "platform": "jd",
        "external_id": sku,
        "title": title,
        "product_url": f"https://item.jd.com/{sku}.html",
        "captured_at": NOW,
        "specifications": tuple(
            PlatformSpecificationObservation(key=key, raw_value=value)
            for key, value in specs.items()
        ),
    }
    values.update(fields)
    return PlatformProductDetail.model_validate(values)


MARKET = tuple(
    listing(str(900 + n), f"示例 24.5英寸 2K {200 + 10 * n}Hz", str(400 + 4 * (200 + 10 * n)))
    for n in range(10)
)


def screening(*candidates: PlatformCandidate):
    return screen_candidates(
        request(),
        (
            PlatformSearchResult(
                platform="jd",
                query="q",
                source_url=HttpUrl("https://search.jd.com/Search?keyword=q"),
                captured_at=NOW,
                candidates=(*candidates, *MARKET),
            ),
        ),
    )


def test_comparison_prefers_specification_facts_and_explains_every_gap() -> None:
    full = listing("1", "KTC 24.5英寸2K 320Hz 满血HDMI2.1", "1195")
    bare = listing("2", "迅龙 24.5英寸 2K 320Hz HDMI2.1", "1034")
    silent = listing("3", "科睿 24.5英寸 2K300Hz 超频320Hz", "1289", seller="科睿专卖店")
    unknown_res = listing("4", "某牌 300Hz 电竞屏", "999")
    details = {
        "1": detail(
            "1",
            "KTC24.5英寸2K 320Hz 满血HDMI2.1 大师25M3",
            {
                "屏幕刷新率": "300Hz",
                "分辨率": "2560*1440",
                "接口": "HDMI DP",
                "支架底座": "普通",
                "电源类型": "外接电源适配器",
                "品牌": "KTC",
            },
            brand="KTC",
            displayed_price=Decimal("1195.2"),
            promotion_conditions=("政府补贴价",),
            seller_name="KTC京东自营旗舰店",
            store_type=StoreType.PLATFORM_SELF_OPERATED,
        ),
        "3": detail(
            "3",
            "科睿 24.5英寸 2K300Hz 超频320Hz",
            {"屏幕刷新率": "320Hz", "接口": "HDMI 2.1 x2", "面板": "Mini LED"},
            conditional_price=Decimal("1289.7"),
            promotion_conditions=("券后价",),
            seller_name="科睿专卖店",
            stock_status="无货",
            in_stock=False,
        ),
    }

    report = build_comparison(
        request(), screening(full, bare, silent, unknown_res), details, maximum_products=8
    )
    by_id = {product.external_id: product for product in report.products}

    ktc = by_id["1"]
    assert (ktc.native_refresh, ktc.native_refresh_source) == (300, FactSource.SPECIFICATION)
    assert ktc.hdmi_claim is HdmiClaim.FULL_21 and ktc.hdmi_verdict is HdmiVerdict.DEPENDS
    assert ktc.price == Decimal("1195.2") and ktc.price_label == "政府补贴价"
    assert ktc.self_operated is True and ktc.brand is not None
    assert any("超频" in note for note in ktc.notes)
    assert any("普通" in note for note in ktc.notes)
    assert any("外置电源" in note for note in ktc.notes)

    koorui = by_id["3"]
    assert koorui.mini_led and koorui.in_stock is False and koorui.self_operated is False
    assert any("券后价" in note and "需满足条件" in note for note in koorui.notes)
    assert not any("需满足条件" in note for note in ktc.notes)
    assert any("需向客服确认" in note for note in koorui.notes)
    assert report.products[-1].external_id == "3"

    assert by_id["2"].native_refresh_source is FactSource.TITLE
    assert any("未读取详情页" in note for note in by_id["2"].notes)
    assert by_id["4"].resolution is None and by_id["4"].hdmi_verdict is HdmiVerdict.UNKNOWN
    assert {"https://item.jd.com/2.html", "https://item.jd.com/4.html"} <= set(
        report.missing_details
    )
    assert "https://item.jd.com/1.html" not in report.missing_details
    assert report.model is not None and report.required_refresh == 201

    markdown = render_comparison_markdown(report)
    assert "满血 HDMI 2.1" in markdown and "HDMI 2.1（带宽未声明）" in markdown
    assert "## 未读取的详情页" in markdown and "24寸 2K 高刷 显示器" in markdown
    assert "¥1195.2（政府补贴价）" in markdown and "科睿专卖店" in markdown
    assert "（样本中无 MiniLED）" in markdown
    assert "## 待官网核实" in markdown
    assert ktc.to_verify == ("原生刷新率（标题与参数表不一致）", "亮度")
    assert "HDMI 版本与带宽（是否 40/48Gbps，HDMI 下能否跑满原生刷新率）" in by_id["2"].to_verify
    assert "https://www.ktc.cn/" in markdown and "品牌官网未收录" in markdown


def test_verdicts_follow_a_known_source_and_missing_requirements() -> None:
    full = listing("1", "KTC 24.5英寸2K 300Hz 满血HDMI2.1", "1195")
    old = listing("2", "旧款 24.5英寸 2K 300Hz HDMI2.0", "899")
    plain = listing("3", "无接口信息 24.5英寸 2K 300Hz", "999")

    known = build_comparison(
        request(), screening(full, old, plain), {}, source=HdmiLink.FRL48, maximum_products=3
    )
    verdicts = {product.external_id: product.hdmi_verdict for product in known.products}
    no_refresh = build_comparison(request(refresh=False), screening(full), {}, maximum_products=1)

    assert verdicts == {"1": HdmiVerdict.YES, "2": HdmiVerdict.NO, "3": HdmiVerdict.UNKNOWN}
    assert no_refresh.products[0].hdmi_verdict is HdmiVerdict.UNKNOWN
    assert no_refresh.required_refresh is None
    markdown = render_comparison_markdown(known)
    assert "frl48" in markdown and "300Hz" in markdown


def test_small_market_sample_and_unpriced_listings_are_not_valued() -> None:
    lonely = screen_candidates(
        request(),
        (
            PlatformSearchResult(
                platform="jd",
                query="q",
                source_url=HttpUrl("https://search.jd.com/Search?keyword=q"),
                captured_at=NOW,
                candidates=(listing("1", "无价格 显示器", None),),
            ),
        ),
    )

    report = build_comparison(request(), lonely, {"1": detail("1", "无价格 显示器", {})})
    markdown = render_comparison_markdown(report)

    assert report.model is None and report.products[0].residual is None
    assert "可比样本不足" in markdown and "无法估值" in markdown
    assert "| 未知 | 未知 |" in markdown  # price and native refresh unknown
    assert "未读取的详情页" not in markdown


@pytest.mark.parametrize("maximum_products", [0, 21])
def test_comparison_size_is_bounded(maximum_products: int) -> None:
    with pytest.raises(ValueError, match="maximum_products"):
        build_comparison(request(), screening(), {}, maximum_products=maximum_products)


def test_value_wording_marks_clear_bargains_and_premiums() -> None:
    report = build_comparison(
        request(), screening(listing("1", "A 24.5英寸 2K 300Hz", "999")), {}, maximum_products=3
    )
    assert report.model is not None
    products = tuple(
        replace(product, residual=residual)
        for product, residual in zip(
            report.products,
            (-10 * report.model.residual_sd, 10 * report.model.residual_sd, 0.0),
            strict=True,
        )
    )

    markdown = render_comparison_markdown(replace(report, products=products))

    assert "明显便宜" in markdown and "明显偏贵" in markdown and "正常范围" in markdown


def test_market_sample_leaves_out_other_segments() -> None:
    kept = listing("1", "普通 24.5英寸 2K 300Hz", "999")
    tn_panel = listing("2", "极速 24.5英寸 2K 300Hz TN面板", "899")
    fast_tn = listing("3", "HKC 24.1英寸 2K 420Hz FastTN", "999")
    far_above = listing("4", "旗舰 24.5英寸 2K 300Hz", "5000")
    other_lines = listing("5", "入门 24.5英寸 1080P 300Hz", "599")
    screened = screen_candidates(
        request(),
        (
            PlatformSearchResult(
                platform="jd",
                query="q",
                source_url=HttpUrl("https://search.jd.com/Search?keyword=q"),
                captured_at=NOW,
                candidates=(kept, tn_panel, fast_tn, far_above, other_lines),
            ),
        ),
    )

    sample = market_sample(request(), screened)

    assert [(item.price, item.refresh_hz) for item in sample] == [(999.0, 300.0)]


def test_fully_documented_product_needs_no_official_check() -> None:
    complete = listing("1", "KTC 24.5英寸 2K 300Hz 满血HDMI2.1", "1100")
    details = {
        "1": detail(
            "1",
            "KTC 24.5英寸 2K 300Hz 满血HDMI2.1",
            {
                "屏幕刷新率": "300Hz",
                "分辨率": "2560*1440",
                "支架底座": "旋转升降",
                "亮度": "400cd/㎡",
            },
            displayed_price=Decimal("1100"),
        )
    }

    report = build_comparison(request(), screening(complete), details, maximum_products=1)

    assert report.products[0].to_verify == ()
    assert "待官网核实" not in render_comparison_markdown(report)


def test_missing_facts_break_ties_but_do_not_outrank_value() -> None:
    # Both detail pages read; the one whose page never states an HDMI version is cheaper for
    # what it offers, so it ranks first despite the unknown HDMI verdict.
    unknown_hdmi = listing("1", "科睿 24.5英寸 2K 300Hz 氧化物技术 HDR400 10bit", "900")
    bare_hdmi = listing("2", "某牌 24.5英寸 2K 300Hz HDMI2.1", "1250")
    unread = listing("3", "未读 24.5英寸 2K 300Hz HDMI2.1", "800")
    no_lines = listing("4", "某牌 300Hz HDMI2.1 显示器", "1000")
    specs = {"屏幕刷新率": "300Hz", "分辨率": "2560*1440", "特性": "硬件低蓝光 DC调光"}
    details = {
        "1": detail("1", unknown_hdmi.title, specs, displayed_price=Decimal("900")),
        "2": detail("2", bare_hdmi.title, specs, displayed_price=Decimal("1250")),
        "4": detail("4", no_lines.title, {}, displayed_price=Decimal("1000")),
    }

    report = build_comparison(
        request(),
        screening(unknown_hdmi, bare_hdmi, unread, no_lines),
        details,
        maximum_products=20,
    )
    ranked = [product.external_id for product in report.products]
    markdown = render_comparison_markdown(report)

    assert ranked.index("1") < ranked.index("2")
    assert ranked.index("2") < ranked.index("3")  # unread detail page comes after read ones
    first = next(product for product in report.products if product.external_id == "1")
    assert first.features == (
        "氧化物 TFT 背板（响应与均匀性通常更好）",
        "HDR400",
        "10bit 色深",
        "硬件低蓝光",
        "DC 调光",
    )
    assert "未知（页面未写 HDMI 版本，不代表不支持）" in markdown
    assert "未知（缺少分辨率或刷新率）" in markdown
    assert "- 特点（页面明示）：氧化物 TFT 背板" in markdown


def ladder_request() -> ShoppingRequest:
    base = request()
    return base.model_copy(
        update={
            "criteria": (
                *base.criteria,
                ShoppingCriterion(
                    key="display_size",
                    hard_requirement=True,
                    minimum=Decimal("23.8"),
                    maximum=Decimal("24.5"),
                    unit="inch",
                ),
            )
        }
    )


def test_brand_ladder_explains_where_the_extra_money_goes() -> None:
    low = listing("1", "KOORUI 24.5英寸 2K 260Hz 硬件低蓝光 HDR400", "859.5")
    high = listing("2", "KOORUI 24.5英寸 2K 300Hz 氧化物技术 HDR600", "1289.7")
    top = listing("5", "KOORUI 24.5英寸 2K 360Hz HDMI2.1 HDR600", "1299")
    lone = listing("3", "KTC 24.5英寸 2K 300Hz 满血HDMI2.1", "1195")
    wrong = listing("4", "AMZFAST 24.5英寸 2K 320Hz", "948")
    koorui = {"品牌": "KOORUI", "分辨率": "2560*1440", "屏幕尺寸": "24.5英寸"}
    details = {
        "1": detail(
            "1",
            low.title,
            {
                **koorui,
                "屏幕刷新率": "260Hz",
                "支架底座": "普通",
                "亮度": "400cd/㎡",
                "电源类型": "外接电源适配器",
            },
            brand="KOORUI",
            model="X5Plus",
            displayed_price=Decimal("859.5"),
            store_type=StoreType.PLATFORM_SELF_OPERATED,
        ),
        "2": detail(
            "2",
            high.title,
            {
                **koorui,
                "屏幕刷新率": "300Hz",
                "支架底座": "升降",
                "亮度": "350cd/㎡",
                "电源类型": "内置电源",
            },
            brand="KOORUI",
            model="Q50X3",
            displayed_price=Decimal("1289.7"),
            store_type=StoreType.PLATFORM_SELF_OPERATED,
        ),
        "5": detail(
            "5",
            top.title,
            {**koorui, "屏幕刷新率": "360Hz"},
            brand="KOORUI（科睿）",
            model="Q50X4",
            displayed_price=Decimal("1299"),
            seller_name="科睿专卖店",
        ),
        "3": detail("3", lone.title, {"屏幕刷新率": "300Hz"}, displayed_price=Decimal("1195")),
        "4": detail(
            "4",
            wrong.title,
            {"分辨率": "1920*1080", "屏幕尺寸": "27英寸", "屏幕刷新率": "420Hz"},
            displayed_price=Decimal("948"),
        ),
    }

    report = build_comparison(
        ladder_request(), screening(low, high, top, lone, wrong), details, maximum_products=1
    )
    ladders = {ladder.brand: ladder for ladder in report.ladders}
    first, second = ladders["KOORUI"].steps
    markdown = render_comparison_markdown(report)

    assert set(ladders) == {"KOORUI"}  # KTC has one eligible model; the mislabelled one is out
    assert first.price_delta == Decimal("430.2") and first.refresh_delta == 40
    assert first.refresh_market_value is not None
    assert "支架 普通→升降" in first.gains and "电源 外接电源适配器→内置电源" in first.gains
    assert "HDR400→HDR600" in first.gains
    assert "页面新写明：氧化物 TFT 背板（响应与均匀性通常更好）" in first.gains
    assert "亮度 400→350 尼特" in first.losses and "页面未写：硬件低蓝光" in first.losses
    assert "HDMI 声明 未写→HDMI 2.1" in second.gains and "变为非自营店铺" in second.losses
    wrong_product = next(p for p in report.products if p.external_id == "4")
    assert report.products[-1] is wrong_product and len(wrong_product.violations) == 2
    assert "## 同品牌上下游：加的钱去哪了" in markdown and "**X5Plus**" in markdown
    assert "不符合（参数表）" in markdown and "- 不符合：参数表屏幕尺寸为 27inch" in markdown


def test_ladder_step_without_visible_differences_says_so() -> None:
    small = listing("3", "KTC 23.8英寸 2K 300Hz", "900")
    a = listing("1", "KTC 24.5英寸 2K 300Hz", "1000")
    b = listing("2", "KTC 24.5英寸 2K 300Hz 新版", "1100")
    specs = {"品牌": "KTC", "屏幕刷新率": "300Hz", "分辨率": "2560*1440", "屏幕尺寸": "24.5英寸"}
    details = {
        "3": detail(
            "3",
            small.title,
            {"尺寸": "见包装", **specs, "屏幕尺寸": "23.8英寸", "亮度": "未标注"},
            brand="KTC",
            displayed_price=Decimal("900"),
        ),
        "1": detail("1", a.title, specs, brand="KTC", displayed_price=Decimal("1000")),
        "2": detail("2", b.title, specs, brand="KTC", displayed_price=Decimal("1100")),
    }
    soft = ladder_request().model_copy(
        update={
            "criteria": (
                *ladder_request().criteria,
                ShoppingCriterion(key="weight", maximum=Decimal("6000"), unit="g"),
            )
        }
    )

    report = build_comparison(soft, screening(small, a, b), details, maximum_products=3)
    first, second = report.ladders[0].steps

    assert first.gains == ("尺寸 23.8→24.5 英寸",)
    assert second.gains == () and second.losses == ()
    assert "参数表上看不出差别" in render_comparison_markdown(report)


def test_unknown_brand_without_declared_brand_is_not_laddered_and_tn_is_not_valued() -> None:
    tn = listing("1", "某牌 24.5英寸 2K 300Hz TN面板", "700")
    nameless = listing("2", "无名 24.5英寸 2K 300Hz", "800")
    details = {
        "2": detail("2", nameless.title, {"屏幕刷新率": "300Hz"}, displayed_price=Decimal("800")),
    }

    report = build_comparison(request(), screening(tn, nameless), details, maximum_products=2)
    by_id = {product.external_id: product for product in report.products}

    assert by_id["1"].residual is None and any("TN" in note for note in by_id["1"].notes)
    assert by_id["2"].brand_key is None and report.ladders == ()

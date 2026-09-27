"""Deterministic product comparison: sourced facts, HDMI feasibility, market value, background.

Every fact records where it came from (the platform parameter table, or only a listing-title
claim), so a marketing title never silently overrides the specification table. Ranking here is a
readable ordering for a purchase decision, not the scored ranking of section 5.4.
"""

# ruff: noqa: RUF001 -- Chinese report copy intentionally uses full-width punctuation.

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from personal_shopping_agent.domain import ShoppingRequest, StoreType
from personal_shopping_agent.domain.measurements import (
    extract_refresh_rate,
    extract_vertical_resolution,
    measurement_for_criterion_key,
)
from personal_shopping_agent.presentation.brands import BrandBackground, brand_background
from personal_shopping_agent.presentation.connectivity import (
    HdmiClaim,
    HdmiLink,
    HdmiRefreshRange,
    classify_hdmi_claim,
    hdmi_refresh_range,
)
from personal_shopping_agent.presentation.market_value import (
    MarketModel,
    MarketObservation,
    fit_market_model,
)
from personal_shopping_agent.sourcing.details import PlatformProductDetail
from personal_shopping_agent.sourcing.recall import RecallScreening, ScreenedCandidate

_MINI_LED = re.compile(r"mini\s*-?\s*led", re.IGNORECASE)
# Screen and comfort features worth surfacing when a listing states them explicitly.
_FEATURES = (
    (re.compile(r"氧化物"), "氧化物 TFT 背板（响应与均匀性通常更好）"),
    (re.compile(r"(?:qd|量子点)\s*-?\s*mini\s*-?\s*led", re.IGNORECASE), "QD-Mini LED 背光"),
    (re.compile(r"(\d{3,4})\s*分区"), "{0} 分区背光"),
    (re.compile(r"hdr\s*(\d{3,4})", re.IGNORECASE), "HDR{0}"),
    (re.compile(r"10\s*-?\s*bit", re.IGNORECASE), "10bit 色深"),
    (re.compile(r"(\d{2,3})\s*%\s*(?:dci\s*-?\s*)?p3", re.IGNORECASE), "{0}% DCI-P3 色域"),
    (re.compile(r"出厂校[色准]"), "出厂校色"),
    (re.compile(r"硬件(?:低蓝光|护眼)"), "硬件低蓝光"),
    (re.compile(r"dc\s*调光", re.IGNORECASE), "DC 调光"),
    (re.compile(r"双侧入光"), "双侧入光背光"),
    (re.compile(r"遮光板"), "遮光板"),
)
_TN_PANEL = re.compile(r"(?<![a-z])tn(?![a-z])|fast\s*tn", re.IGNORECASE)
_GRID = re.compile(r"(\d{3,4})\s*[x\u00d7*\uff0a]\s*(\d{3,4})")
_WIDTH_FOR_LINES = {1080: 1920, 1440: 2560, 2160: 3840}
DETAIL_KEYS = (
    ("接口", "接口"),
    ("支架底座", "支架"),
    ("亮度", "亮度"),
    ("HDR", "HDR"),
    ("面板", "面板"),
    ("电源类型", "电源"),
    ("产地", "产地"),
)


class FactSource(StrEnum):
    """Where a compared fact came from, strongest first."""

    SPECIFICATION = "参数表"
    TITLE = "标题宣称"


class HdmiVerdict(StrEnum):
    """Whether the required refresh rate is reachable over HDMI."""

    YES = "能"
    DEPENDS = "取决于电脑/接口带宽"
    NO = "不能"
    UNKNOWN = "未知"


@dataclass(frozen=True, slots=True)
class ProductComparison:
    """One product's comparable, sourced facts and derived judgements."""

    external_id: str
    title: str
    url: str
    seller: str | None
    self_operated: bool | None
    price: Decimal | None
    price_label: str | None
    native_refresh: int | None
    native_refresh_source: FactSource | None
    title_refresh: int | None
    resolution: tuple[int, int] | None
    hdmi_claim: HdmiClaim
    hdmi_range: HdmiRefreshRange | None
    hdmi_verdict: HdmiVerdict
    mini_led: bool
    facts: tuple[tuple[str, str], ...]
    market_estimate: float | None
    residual: float | None
    brand: BrandBackground | None
    detail_read: bool
    in_stock: bool | None
    notes: tuple[str, ...]
    to_verify: tuple[str, ...]
    features: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ComparisonReport:
    """Ordered comparison plus the model and assumptions behind it."""

    query: str
    required_refresh: int | None
    source: HdmiLink | None
    model: MarketModel | None
    products: tuple[ProductComparison, ...]
    missing_details: tuple[str, ...]


def _criterion_minimum(request: ShoppingRequest, canonical_key: str) -> Decimal | None:
    for criterion in request.criteria:
        definition = measurement_for_criterion_key(criterion.key)
        if definition is not None and definition.canonical_key == canonical_key:
            return criterion.minimum if isinstance(criterion.minimum, Decimal) else None
    return None


def _spec(detail: PlatformProductDetail | None, key: str) -> str | None:
    if detail is None:
        return None
    return next((item.raw_value for item in detail.specifications if item.key == key), None)


def _resolution(detail: PlatformProductDetail | None, title: str) -> tuple[int, int] | None:
    grid = _GRID.search(_spec(detail, "分辨率") or "")
    if grid is not None:
        return int(grid.group(1)), int(grid.group(2))
    lines = extract_vertical_resolution(title)
    if lines is None or int(lines) not in _WIDTH_FOR_LINES:
        return None
    return _WIDTH_FOR_LINES[int(lines)], int(lines)


def _verdict(hdmi_range: HdmiRefreshRange | None, required: int | None) -> HdmiVerdict:
    if hdmi_range is None or required is None:
        return HdmiVerdict.UNKNOWN
    if hdmi_range.lowest >= required:
        return HdmiVerdict.YES
    if hdmi_range.highest < required:
        return HdmiVerdict.NO
    return HdmiVerdict.DEPENDS


def market_sample(
    request: ShoppingRequest, screening: RecallScreening
) -> tuple[MarketObservation, ...]:
    """Comparable priced listings with a stated refresh rate (and resolution, when required)."""

    lines = _criterion_minimum(request, "vertical_resolution")
    ceiling = request.budget.stretch_maximum or request.budget.maximum
    # Listings priced beyond twice the ceiling, or TN panels, sit in other market segments.
    price_cap = float(ceiling.amount) * 2
    sample: list[MarketObservation] = []
    for item in (*screening.shortlisted, *screening.rejected):
        candidate = item.candidate
        refresh = extract_refresh_rate(candidate.title)
        stated_lines = extract_vertical_resolution(candidate.title)
        if candidate.displayed_price is None or refresh is None:
            continue
        if lines is not None and stated_lines != lines:
            continue
        if float(candidate.displayed_price) > price_cap or _TN_PANEL.search(candidate.title):
            continue
        sample.append(
            MarketObservation(
                price=float(candidate.displayed_price),
                refresh_hz=float(refresh),
                mini_led=bool(_MINI_LED.search(candidate.title)),
            )
        )
    return tuple(sample)


def _compare_one(
    item: ScreenedCandidate,
    detail: PlatformProductDetail | None,
    *,
    required: int | None,
    source: HdmiLink | None,
    model: MarketModel | None,
) -> ProductComparison:
    candidate = item.candidate
    title = detail.title if detail is not None else candidate.title
    notes: list[str] = []

    spec_refresh = extract_refresh_rate(_spec(detail, "屏幕刷新率") or "")
    title_refresh = extract_refresh_rate(title)
    native = spec_refresh if spec_refresh is not None else title_refresh
    native_source = (
        FactSource.SPECIFICATION
        if spec_refresh is not None
        else FactSource.TITLE
        if title_refresh is not None
        else None
    )
    if spec_refresh is not None and title_refresh is not None and title_refresh != spec_refresh:
        notes.append(
            f"标题写 {title_refresh}Hz，参数表写 {spec_refresh}Hz"
            + ("（标题多为超频值）" if title_refresh > spec_refresh else "，原生刷新率需向客服确认")
        )

    ports = _spec(detail, "接口")
    claim = classify_hdmi_claim(" ".join(part for part in (ports or "", title) if part))
    if claim in (HdmiClaim.FULL_21, HdmiClaim.BARE_21) and classify_hdmi_claim(ports or "") in (
        HdmiClaim.UNKNOWN,
        HdmiClaim.HDMI_20,
    ):
        notes.append("HDMI 2.1 只见于标题宣称" + (f"，参数表“接口”仅写“{ports}”" if ports else ""))
    if claim is HdmiClaim.BARE_21:
        notes.append("未声明 HDMI 2.1 带宽：若只是 TMDS 规格，走 HDMI 只能到约 2K 144Hz")
    if claim is HdmiClaim.UNKNOWN:
        notes.append("未找到 HDMI 版本信息，接入笔记本 HDMI 前需向客服确认")

    resolution = _resolution(detail, title)
    hdmi_range = (
        None
        if native is None or resolution is None
        else hdmi_refresh_range(claim, int(native), resolution[0], resolution[1], source)
    )

    if detail is not None:
        price = detail.displayed_price or detail.conditional_price or detail.list_price
        label = detail.promotion_conditions[0] if detail.promotion_conditions else None
        self_operated: bool | None = detail.store_type is StoreType.PLATFORM_SELF_OPERATED
        seller = detail.seller_name
        if detail.displayed_price is None and detail.conditional_price is not None:
            notes.append(f"到手价为“{label or '活动价'}”，需满足条件才能拿到")
    else:
        price, label, seller = candidate.displayed_price, None, candidate.seller_name
        self_operated = None if seller is None else "京东自营" in seller
        notes.append("未读取详情页：规格只来自搜索标题")
    if self_operated is False:
        notes.append(f"非京东自营（{seller}）")
    if "外接" in (_spec(detail, "电源类型") or ""):
        notes.append("外置电源适配器")
    if detail is not None and detail.in_stock is False:
        notes.append(f"当前{detail.stock_status or '无货'}")
    stand = _spec(detail, "支架底座")
    if stand is not None and not any(word in stand for word in ("升降", "旋转")):
        notes.append(f"支架为“{stand}”，不能升降旋转")

    mini_led = bool(_MINI_LED.search(title)) or "mini" in (_spec(detail, "面板") or "").casefold()
    estimate = None if model is None or native is None else model.estimate(float(native), mini_led)
    residual = None if estimate is None or price is None else float(price) - estimate
    brand = brand_background(detail.brand if detail is not None else None, title)
    if brand is None:
        notes.append("品牌背后公司未核实")

    feature_text = " ".join(
        part for part in (title, _spec(detail, "特性") or "", _spec(detail, "HDR") or "") if part
    )
    features: list[str] = []
    for pattern, template in _FEATURES:
        match = pattern.search(feature_text)
        if match is not None:
            features.append(template.format(*match.groups()))
    to_verify: list[str] = []
    if claim is not HdmiClaim.FULL_21:
        to_verify.append("HDMI 版本与带宽（是否 40/48Gbps，HDMI 下能否跑满原生刷新率）")
    if native_source is not FactSource.SPECIFICATION:
        to_verify.append("原生刷新率")
    elif title_refresh is not None and title_refresh != spec_refresh:
        to_verify.append("原生刷新率（标题与参数表不一致）")
    for key, label_name in (("支架底座", "支架调节"), ("亮度", "亮度")):
        if _spec(detail, key) is None:
            to_verify.append(label_name)

    return ProductComparison(
        external_id=candidate.external_id,
        title=title,
        url=str(candidate.product_url),
        seller=seller,
        self_operated=self_operated,
        price=price,
        price_label=label,
        native_refresh=None if native is None else int(native),
        native_refresh_source=native_source,
        title_refresh=None if title_refresh is None else int(title_refresh),
        resolution=resolution,
        hdmi_claim=claim,
        hdmi_range=hdmi_range,
        hdmi_verdict=_verdict(hdmi_range, required),
        mini_led=mini_led,
        facts=tuple(
            (label_name, value)
            for key, label_name in DETAIL_KEYS
            if (value := _spec(detail, key)) is not None
        ),
        market_estimate=estimate,
        residual=residual,
        brand=brand,
        detail_read=detail is not None,
        in_stock=None if detail is None else detail.in_stock,
        notes=tuple(notes),
        to_verify=tuple(to_verify),
        features=tuple(features),
    )


def build_comparison(
    request: ShoppingRequest,
    screening: RecallScreening,
    details: Mapping[str, PlatformProductDetail],
    *,
    source: HdmiLink | None = None,
    maximum_products: int = 8,
) -> ComparisonReport:
    """Compare the leading shortlisted products; unread detail pages are listed as missing."""

    if not 1 <= maximum_products <= 20:
        raise ValueError("maximum_products must be between 1 and 20")
    required_decimal = _criterion_minimum(request, "refresh_rate")
    required = None if required_decimal is None else int(required_decimal)
    model = fit_market_model(market_sample(request, screening))
    leading: Sequence[ScreenedCandidate] = screening.shortlisted[:maximum_products]
    products = [
        _compare_one(
            item,
            details.get(item.candidate.external_id),
            required=required,
            source=source,
            model=model,
        )
        for item in leading
    ]

    def order(
        product: ProductComparison,
    ) -> tuple[bool, bool, bool, bool, float, bool, Decimal]:
        # Only facts that rule a product out move it down; a missing fact ("unknown") is a
        # tie-breaker, not a penalty that outweighs price and value. Products whose detail page
        # was not read come after read ones: their price and stock are unverified search data.
        return (
            product.in_stock is False,
            not product.detail_read,
            product.hdmi_verdict is HdmiVerdict.NO,
            product.hdmi_verdict is HdmiVerdict.DEPENDS and product.hdmi_claim is HdmiClaim.HDMI_20,
            float("inf") if product.residual is None else product.residual,
            product.hdmi_verdict is HdmiVerdict.UNKNOWN,
            Decimal("Infinity") if product.price is None else product.price,
        )

    return ComparisonReport(
        query=request.query,
        required_refresh=required,
        source=source,
        model=model,
        products=tuple(sorted(products, key=order)),
        missing_details=tuple(
            str(item.candidate.product_url)
            for item in leading
            if item.candidate.external_id not in details
        ),
    )

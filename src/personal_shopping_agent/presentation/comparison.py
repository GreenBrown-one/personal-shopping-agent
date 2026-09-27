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
from itertools import pairwise

from personal_shopping_agent.domain import ShoppingRequest, StoreType
from personal_shopping_agent.domain.measurements import (
    extract_refresh_rate,
    extract_vertical_resolution,
    measurement_for_criterion_key,
    normalize_measurement,
    plain_decimal,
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
    model: str | None = None
    brand_key: str | None = None
    violations: tuple[str, ...] = ()
    size_inch: Decimal | None = None
    brightness_nits: int | None = None
    stand: str | None = None
    power: str | None = None


@dataclass(frozen=True, slots=True)
class LadderStep:
    """What the extra money buys from one model of a brand to the next dearer one."""

    lower: ProductComparison
    upper: ProductComparison
    price_delta: Decimal
    refresh_delta: int | None
    refresh_market_value: float | None
    gains: tuple[str, ...]
    losses: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BrandLadder:
    """One brand's compared models from cheapest to dearest."""

    brand: str
    company: str | None
    steps: tuple[LadderStep, ...]


@dataclass(frozen=True, slots=True)
class ComparisonReport:
    """Ordered comparison plus the model and assumptions behind it."""

    query: str
    required_refresh: int | None
    source: HdmiLink | None
    model: MarketModel | None
    products: tuple[ProductComparison, ...]
    missing_details: tuple[str, ...]
    ladders: tuple[BrandLadder, ...] = ()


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


_CRITERION_LABELS = {
    "display_size": "屏幕尺寸",
    "vertical_resolution": "分辨率（纵向像素）",
    "refresh_rate": "刷新率",
}


def _spec_measure(detail: PlatformProductDetail | None, canonical_key: str) -> Decimal | None:
    if detail is None:
        return None
    for item in detail.specifications:
        definition = measurement_for_criterion_key(item.key)
        if definition is not None and definition.canonical_key == canonical_key:
            value = normalize_measurement(item.raw_value, definition)
            if value is not None:
                return plain_decimal(value)
    return None


def _specification_violations(
    request: ShoppingRequest, detail: PlatformProductDetail | None
) -> tuple[str, ...]:
    """Hard requirements the parameter table contradicts (titles can advertise another SKU)."""

    violations: list[str] = []
    for criterion in request.criteria:
        definition = measurement_for_criterion_key(criterion.key)
        if not criterion.hard_requirement or definition is None:
            continue
        value = _spec_measure(detail, definition.canonical_key)
        minimum = criterion.minimum if isinstance(criterion.minimum, Decimal) else None
        maximum = criterion.maximum if isinstance(criterion.maximum, Decimal) else None
        if value is not None and (
            (minimum is not None and value < minimum) or (maximum is not None and value > maximum)
        ):
            label = _CRITERION_LABELS.get(definition.canonical_key, definition.canonical_key)
            violations.append(f"参数表{label}为 {value}{definition.canonical_unit}，不满足硬性要求")
    return tuple(violations)


def _compare_one(
    request: ShoppingRequest,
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
    tn_panel = bool(_TN_PANEL.search(title))
    if tn_panel:
        notes.append("TN 面板，不在市场估值样本范围内，未估值")
    estimate = (
        None
        if model is None or native is None or tn_panel
        else model.estimate(float(native), mini_led)
    )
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

    violations = _specification_violations(request, detail)
    size = _spec_measure(detail, "display_size")
    brightness = re.search(r"(\d{2,4})", _spec(detail, "亮度") or "")
    brand_key = (
        brand.names[0]
        if brand is not None
        else None
        if detail is None or detail.brand is None
        else re.split(r"[（(]", detail.brand)[0].strip() or None
    )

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
        model=None if detail is None else detail.model,
        brand_key=brand_key,
        violations=violations,
        size_inch=size,
        brightness_nits=None if brightness is None else int(brightness.group(1)),
        stand=_spec(detail, "支架底座"),
        power=_spec(detail, "电源类型"),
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
    # Leading candidates plus any other shortlisted listing whose detail page was read, so a
    # brand's cheaper or dearer sibling can be compared (capped at 20 products).
    leading: Sequence[ScreenedCandidate] = [
        *screening.shortlisted[:maximum_products],
        *(
            item
            for item in screening.shortlisted[maximum_products:]
            if item.candidate.external_id in details
        ),
    ][:20]
    products = [
        _compare_one(
            request,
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
    ) -> tuple[bool, bool, bool, bool, bool, float, bool, Decimal]:
        # Only facts that rule a product out move it down; a missing fact ("unknown") is a
        # tie-breaker, not a penalty that outweighs price and value. Products whose detail page
        # was not read come after read ones: their price and stock are unverified search data.
        return (
            bool(product.violations),
            product.in_stock is False,
            not product.detail_read,
            product.hdmi_verdict is HdmiVerdict.NO,
            product.hdmi_verdict is HdmiVerdict.DEPENDS and product.hdmi_claim is HdmiClaim.HDMI_20,
            float("inf") if product.residual is None else product.residual,
            product.hdmi_verdict is HdmiVerdict.UNKNOWN,
            Decimal("Infinity") if product.price is None else product.price,
        )

    ordered_products = tuple(sorted(products, key=order))
    return ComparisonReport(
        ladders=build_ladders(ordered_products, model),
        query=request.query,
        required_refresh=required,
        source=source,
        model=model,
        products=ordered_products,
        missing_details=tuple(
            str(item.candidate.product_url)
            for item in leading
            if item.candidate.external_id not in details
        ),
    )


_HDMI_RANK = {
    HdmiClaim.UNKNOWN: 0,
    HdmiClaim.HDMI_20: 1,
    HdmiClaim.BARE_21: 2,
    HdmiClaim.FULL_21: 3,
}
_HDMI_LABEL = {
    HdmiClaim.UNKNOWN: "未写",
    HdmiClaim.HDMI_20: "HDMI 2.0",
    HdmiClaim.BARE_21: "HDMI 2.1",
    HdmiClaim.FULL_21: "满血 HDMI 2.1",
}


def _stand_rank(stand: str | None) -> int | None:
    if stand is None:
        return None
    return int("升降" in stand) + int("旋转" in stand)


def _compare_pair(
    lower: ProductComparison, upper: ProductComparison
) -> tuple[list[str], list[str]]:
    gains: list[str] = []
    losses: list[str] = []

    def note(better: bool, text: str) -> None:
        (gains if better else losses).append(text)

    if (
        lower.size_inch is not None
        and upper.size_inch is not None
        and upper.size_inch != lower.size_inch
    ):
        note(upper.size_inch > lower.size_inch, f"尺寸 {lower.size_inch}→{upper.size_inch} 英寸")
    if _HDMI_RANK[upper.hdmi_claim] != _HDMI_RANK[lower.hdmi_claim]:
        note(
            _HDMI_RANK[upper.hdmi_claim] > _HDMI_RANK[lower.hdmi_claim],
            f"HDMI 声明 {_HDMI_LABEL[lower.hdmi_claim]}→{_HDMI_LABEL[upper.hdmi_claim]}",
        )
    low_stand, high_stand = _stand_rank(lower.stand), _stand_rank(upper.stand)
    if low_stand is not None and high_stand is not None and low_stand != high_stand:
        note(high_stand > low_stand, f"支架 {lower.stand}→{upper.stand}")
    if (
        lower.brightness_nits is not None
        and upper.brightness_nits is not None
        and lower.brightness_nits != upper.brightness_nits
    ):
        note(
            upper.brightness_nits > lower.brightness_nits,
            f"亮度 {lower.brightness_nits}→{upper.brightness_nits} 尼特",
        )
    if lower.power is not None and upper.power is not None and lower.power != upper.power:
        note("内置" in upper.power, f"电源 {lower.power}→{upper.power}")
    low_hdr = next((f for f in lower.features if f.startswith("HDR")), None)
    high_hdr = next((f for f in upper.features if f.startswith("HDR")), None)
    if low_hdr is not None and high_hdr is not None and low_hdr != high_hdr:
        note(int(high_hdr[3:]) > int(low_hdr[3:]), f"{low_hdr}→{high_hdr}")
    lower_rest = [f for f in lower.features if not f.startswith("HDR") or high_hdr is None]
    upper_rest = [f for f in upper.features if not f.startswith("HDR") or low_hdr is None]
    gains += [f"页面新写明：{f}" for f in upper_rest if f not in lower.features]
    losses += [f"页面未写：{f}" for f in lower_rest if f not in upper.features]
    if lower.self_operated is True and upper.self_operated is False:
        losses.append("变为非自营店铺")
    return gains, losses


def build_ladders(
    products: Sequence[ProductComparison], model: MarketModel | None
) -> tuple[BrandLadder, ...]:
    """Group eligible, priced models by brand and explain each step up in price."""

    groups: dict[str, list[ProductComparison]] = {}
    for product in products:
        if (
            product.brand_key is None
            or product.price is None
            or product.violations
            or product.in_stock is False
            or not product.detail_read
        ):
            continue
        groups.setdefault(product.brand_key, []).append(product)
    per_hz = None if model is None else model.coefficients[1]
    ladders: list[BrandLadder] = []
    for brand, members in groups.items():
        if len(members) < 2:
            continue
        ordered = sorted(members, key=lambda product: product.price or Decimal(0))
        steps: list[LadderStep] = []
        for lower, upper in pairwise(ordered):
            refresh_delta = (
                None
                if lower.native_refresh is None or upper.native_refresh is None
                else upper.native_refresh - lower.native_refresh
            )
            gains, losses = _compare_pair(lower, upper)
            steps.append(
                LadderStep(
                    lower=lower,
                    upper=upper,
                    price_delta=(upper.price or Decimal(0)) - (lower.price or Decimal(0)),
                    refresh_delta=refresh_delta,
                    refresh_market_value=None
                    if per_hz is None or refresh_delta is None
                    else per_hz * refresh_delta,
                    gains=tuple(gains),
                    losses=tuple(losses),
                )
            )
        company = ordered[0].brand.company if ordered[0].brand is not None else None
        ladders.append(BrandLadder(brand=brand, company=company, steps=tuple(steps)))
    return tuple(ladders)

"""Markdown rendering of a product comparison; deterministic and free of page-provided markup."""

# ruff: noqa: RUF001 -- Chinese report copy intentionally uses full-width punctuation.

from personal_shopping_agent.presentation.comparison import (
    ComparisonReport,
    HdmiVerdict,
    LadderStep,
    ProductComparison,
)
from personal_shopping_agent.presentation.connectivity import HdmiClaim

_CLAIM_TEXT = {
    HdmiClaim.FULL_21: "满血 HDMI 2.1",
    HdmiClaim.BARE_21: "HDMI 2.1（带宽未声明）",
    HdmiClaim.HDMI_20: "HDMI 2.0",
    HdmiClaim.UNKNOWN: "未声明",
}


def _cell(value: str) -> str:
    # Page text is data: neutralise table and inline-markup characters before rendering.
    for character in ("|", "`", "*", "_", "[", "]", "<", ">"):
        value = value.replace(character, " ")
    return " ".join(value.split())


def _short(title: str, limit: int = 34) -> str:
    title = _cell(title)
    return title if len(title) <= limit else f"{title[: limit - 1]}…"


def _value_text(product: ProductComparison, residual_sd: float | None) -> str:
    if product.residual is None or residual_sd is None:
        return "无法估值"
    amount = f"{product.residual:+.0f} 元"
    if product.residual <= -residual_sd:
        return f"{amount}（明显便宜）"
    if product.residual >= residual_sd:
        return f"{amount}（明显偏贵）"
    return f"{amount}（正常范围）"


def _hdmi_text(product: ProductComparison) -> str:
    if product.hdmi_range is None:
        return "无法计算"
    low, high = product.hdmi_range.lowest, product.hdmi_range.highest
    return f"{high}Hz" if low == high else f"{low}–{high}Hz"


def _verdict_text(product: ProductComparison) -> str:
    if product.violations:
        return "不符合（参数表）"
    if product.hdmi_verdict is not HdmiVerdict.UNKNOWN:
        return str(product.hdmi_verdict)
    if product.hdmi_claim is HdmiClaim.UNKNOWN:
        return "未知（页面未写 HDMI 版本，不代表不支持）"
    return "未知（缺少分辨率或刷新率）"


def _refresh_text(product: ProductComparison) -> str:
    if product.native_refresh is None:
        return "未知"
    source = "" if product.native_refresh_source is None else f"（{product.native_refresh_source}）"
    return f"{product.native_refresh}Hz{source}"


def _price_text(product: ProductComparison) -> str:
    if product.price is None:
        return "未知"
    label = "" if product.price_label is None else f"（{_cell(product.price_label)}）"
    return f"¥{product.price}{label}"


def _store_text(product: ProductComparison) -> str:
    if product.self_operated is True:
        return "京东自营"
    if product.self_operated is False:
        return _cell(product.seller or "第三方")
    return "未知"


def _name(product: ProductComparison) -> str:
    return _cell(product.model) if product.model else _short(product.title, 20)


def _step_text(step: LadderStep) -> str:
    parts = [
        f"**{_name(step.lower)}**（¥{step.lower.price}）→ **{_name(step.upper)}**"
        f"（¥{step.upper.price}）：多花 ¥{step.price_delta}"
    ]
    if step.refresh_delta:
        value = (
            ""
            if step.refresh_market_value is None
            else f"，按市场价约值 ¥{step.refresh_market_value:.0f}"
        )
        parts.append(f"原生刷新率 {step.refresh_delta:+d}Hz{value}")
    if step.gains:
        parts.append("多了：" + "、".join(step.gains))
    if step.losses:
        parts.append("少了：" + "、".join(step.losses))
    if not step.gains and not step.losses and not step.refresh_delta:
        parts.append("参数表上看不出差别，差价可能来自品牌溢价或未披露的配置")
    return "；".join(parts)


def render_comparison_markdown(report: ComparisonReport) -> str:
    """Render the comparison with every assumption and data gap stated."""

    model = report.model
    residual_sd = None if model is None else model.residual_sd
    source = "未提供（按最好和最坏两种情况计算）" if report.source is None else report.source.value
    required = "未设定" if report.required_refresh is None else f"≥ {report.required_refresh}Hz"
    lines = [
        f"# 商品对比：{_cell(report.query)}",
        "",
        f"- 需要的刷新率：{required}；你的电脑 HDMI 能力：{source}",
        "- 事实来源：“参数表”来自商品详情页规格；“标题宣称”只来自商品标题，可信度较低。",
        "",
        "## 总览",
        "",
        "| # | 商品 | 到手价 | 原生刷新率 | HDMI | HDMI 可达 | 能否满足 "
        "| 相对市场价 | 店铺 | 背后公司 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for index, product in enumerate(report.products, start=1):
        company = "未核实" if product.brand is None else _cell(product.brand.company)
        lines.append(
            f"| {index} | {_short(product.title)} | {_price_text(product)} | "
            f"{_refresh_text(product)} | {_CLAIM_TEXT[product.hdmi_claim]} | "
            f"{_hdmi_text(product)} | {_verdict_text(product)} | "
            f"{_value_text(product, residual_sd)} | {_store_text(product)} | {company} |"
        )
    lines += ["", "## 逐款说明", ""]
    for index, product in enumerate(report.products, start=1):
        lines += [f"### {index}. {_cell(product.title)}", "", f"- 链接：{product.url}"]
        if product.features:
            lines.append(f"- 特点（页面明示）：{'；'.join(product.features)}")
        if product.facts:
            facts = "；".join(f"{name} {_cell(value)}" for name, value in product.facts)
            lines.append(f"- 参数表：{facts}")
        if product.brand is not None:
            lines.append(
                f"- 背后公司：{product.brand.company}，{product.brand.relation}"
                f"（来源：[{product.brand.source_title}]({product.brand.source_url})）"
            )
        lines += [f"- 不符合：{_cell(violation)}" for violation in product.violations]
        lines += [f"- 注意：{_cell(note)}" for note in product.notes]
        if product.hdmi_verdict is HdmiVerdict.DEPENDS:
            lines.append("- 能否跑满取决于你电脑 HDMI 口的带宽，提供电脑型号后可给出确定结论")
        lines.append("")
    if report.ladders:
        lines += ["## 同品牌上下游：加的钱去哪了", ""]
        for ladder in report.ladders:
            company = "" if ladder.company is None else f"（{ladder.company}）"
            lines.append(f"### {_cell(ladder.brand)}{company}")
            lines.append("")
            lines += [f"- {_step_text(step)}" for step in ladder.steps]
            lines.append("")
    lines += ["## 方法与局限", ""]
    if model is None:
        lines.append("- 市场估值：可比样本不足，未估值。")
    else:
        intercept, per_hz, mini_led = model.coefficients
        mini_text = (
            f" + {mini_led:.0f}×MiniLED" if model.mini_led_identified else "（样本中无 MiniLED）"
        )
        lines.append(
            f"- 市场估值：用本次召回的 {model.observations} 个可比商品拟合"
            f" 价格 ≈ {intercept:.0f} + {per_hz:.2f}×刷新率{mini_text}，残差标准差"
            f" {model.residual_sd:.0f} 元；差额在一个标准差内都算正常。"
        )
    lines += [
        "- HDMI 可达刷新率按 VESA CVT-R2 时序、8bit、不压缩（DSC）计算；"
        "HDMI 2.0 约到 2K 144Hz，2K 300Hz 需要 40Gbps 以上的 HDMI 2.1。",
        "- 价格为采集时展示价，可能含补贴或活动条件，下单前以页面为准。",
    ]
    pending = [product for product in report.products if product.to_verify]
    if pending:
        lines += ["", "## 待官网核实", ""]
        for product in pending:
            site = (
                "品牌官网未收录，需手动查找"
                if product.brand is None or product.brand.official_site is None
                else product.brand.official_site
            )
            lines.append(f"- {_short(product.title)}：{'、'.join(product.to_verify)}（{site}）")
    if report.missing_details:
        lines += ["", "## 未读取的详情页", ""]
        lines += [f"- {url}" for url in report.missing_details]
    return "\n".join(lines) + "\n"

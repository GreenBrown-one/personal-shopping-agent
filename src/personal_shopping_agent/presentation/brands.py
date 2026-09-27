"""Brand-to-company background with provenance, checked by hand; unknown brands stay unknown."""

# ruff: noqa: RUF001 -- Chinese company names intentionally use full-width punctuation.

from dataclasses import dataclass

CHECKED_ON = "2026-09-26"


@dataclass(frozen=True, slots=True)
class BrandBackground:
    """Who stands behind a brand, and where that was checked."""

    names: tuple[str, ...]
    company: str
    relation: str
    source_title: str
    source_url: str
    official_site: str | None = None


BRAND_BACKGROUNDS = (
    BrandBackground(
        ("KTC",),
        "深圳市康冠科技股份有限公司（深交所 001308）",
        "自有品牌；1995 年起从事显示终端研发制造",
        "康冠科技官网：康冠品牌的力量",
        "https://www.ktc.cn/press/1758.html",
        "https://www.ktc.cn/",
    ),
    BrandBackground(
        ("KOORUI", "科睿"),
        "惠科股份",
        "惠科旗下子品牌，与 HKC 共用生产线和技术资源",
        "中关村在线：KOORUI科睿和HKC系兄弟品牌",
        "https://news.zol.com.cn/922/9221324.html",
        "https://cn.koorui.net/",
    ),
    BrandBackground(
        ("HKC",),
        "惠科股份",
        "惠科自有品牌，惠科本身生产显示面板",
        "中关村在线：KOORUI科睿和HKC系兄弟品牌",
        "https://news.zol.com.cn/922/9221324.html",
    ),
    BrandBackground(
        ("飞利浦", "PHILIPS"),
        "冠捷科技（TPV）",
        "飞利浦显示器品牌授权给冠捷在全球与中国销售；冠捷同时拥有 AOC",
        "冠捷科技公司简介",
        "https://www.tpv-tech.com/profile.html",
        "https://www.philips.com.cn/",
    ),
    BrandBackground(
        ("AOC",),
        "冠捷科技（TPV）",
        "冠捷自有品牌",
        "冠捷科技公司简介",
        "https://www.tpv-tech.com/profile.html",
    ),
    BrandBackground(
        ("AMZFAST", "迅龙"),
        "彩迅集团",
        "彩迅集团旗下电竞显示器品牌，国内市场较新；品牌宣传屏幕 5 年质保（需按型号向客服确认）",
        "太平洋科技：AMZFAST 品牌介绍",
        "https://diy.pconline.com.cn/1909/19095233.html",
        "https://www.amzfast.com/zh-cn",
    ),
)


def brand_background(brand: str | None, title: str) -> BrandBackground | None:
    """Match the declared brand first, then a brand name at the start of the title."""

    folded_title = title.casefold()
    for background in BRAND_BACKGROUNDS:
        names = tuple(name.casefold() for name in background.names)
        if brand is not None and any(name in brand.casefold() for name in names):
            return background
    for background in BRAND_BACKGROUNDS:
        if any(folded_title.startswith(name.casefold()) for name in background.names):
            return background
    return None

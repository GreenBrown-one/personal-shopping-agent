"""`compare`: recall screening plus saved detail pages turned into a comparison report."""

import asyncio
from pathlib import Path

from personal_shopping_agent.domain import ShoppingRequest
from personal_shopping_agent.presentation.comparison import ComparisonReport, build_comparison
from personal_shopping_agent.presentation.connectivity import HdmiLink
from personal_shopping_agent.sourcing.browser.saved_pages import SavedPageCollector
from personal_shopping_agent.sourcing.details import (
    PlatformDetailParseError,
    PlatformProductDetail,
)
from personal_shopping_agent.sourcing.discovery import PlatformSearchResult
from personal_shopping_agent.sourcing.platforms import JDDetailAdapter, JDSearchAdapter
from personal_shopping_agent.sourcing.platforms.jd import jd_page_key
from personal_shopping_agent.sourcing.recall import build_recall_queries, screen_candidates


async def _read(
    request: ShoppingRequest, collector: SavedPageCollector, maximum_products: int
) -> tuple[list[PlatformSearchResult], dict[str, PlatformProductDetail]]:
    search = JDSearchAdapter()
    results: list[PlatformSearchResult] = []
    for query in build_recall_queries(request):
        url = search.build_search_url(query)
        if collector.is_saved(url):
            page = await collector.open(url)
            results.append(search.parse_search(query, page, maximum_candidates=100))
    screening = screen_candidates(request, results)
    details: dict[str, PlatformProductDetail] = {}
    adapter = JDDetailAdapter()
    for item in screening.shortlisted[:maximum_products]:
        url = str(item.candidate.product_url)
        if not collector.is_saved(url):
            continue
        try:
            details[item.candidate.external_id] = adapter.parse_detail(
                item.candidate, await collector.open(url)
            )
        except PlatformDetailParseError:
            continue
    return results, details


def build_comparison_report(
    request: ShoppingRequest,
    inbox: Path,
    *,
    source: HdmiLink | None = None,
    maximum_products: int = 8,
) -> ComparisonReport | None:
    """Compare from saved pages; None when no recall search page is saved yet."""

    collector = SavedPageCollector(inbox, jd_page_key)
    results, details = asyncio.run(_read(request, collector, maximum_products))
    if not results:
        return None
    return build_comparison(
        request,
        screen_candidates(request, results),
        details,
        source=source,
        maximum_products=maximum_products,
    )

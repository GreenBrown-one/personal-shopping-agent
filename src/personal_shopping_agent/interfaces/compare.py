"""`compare`: recall screening plus detail pages turned into a comparison report.

Pages come either from the user's saved pages (default, no network) or, with explicit opt-in,
from the program driving a dedicated local Chrome profile within the personal-scale budget.
"""

import asyncio
from pathlib import Path
from typing import Protocol

from personal_shopping_agent.domain import ShoppingRequest
from personal_shopping_agent.presentation.comparison import ComparisonReport, build_comparison
from personal_shopping_agent.presentation.connectivity import HdmiLink
from personal_shopping_agent.sourcing.browser.budget import DailyPageBudget
from personal_shopping_agent.sourcing.browser.saved_pages import SavedPageCollector
from personal_shopping_agent.sourcing.details import (
    PlatformDetailParseError,
    PlatformProductDetail,
)
from personal_shopping_agent.sourcing.discovery import (
    CollectedPage,
    PlatformAccessRestrictedError,
    PlatformSearchResult,
)
from personal_shopping_agent.sourcing.platforms import JDDetailAdapter, JDSearchAdapter
from personal_shopping_agent.sourcing.platforms.jd import jd_page_key
from personal_shopping_agent.sourcing.recall import (
    MAXIMUM_RECALL_CANDIDATES,
    build_recall_queries,
    count_unique_candidates,
    screen_candidates,
)

MAXIMUM_LIVE_DETAIL_PAGES = 10


class PageSource(Protocol):
    """Where pages come from: saved files or a live, budgeted browser."""

    # Whether reading beyond the leading candidates is free (saved files, no network).
    reads_are_free: bool

    def available(self, url: str) -> bool: ...

    async def open(self, url: str) -> CollectedPage: ...


class SavedPageSource:
    """Pages the user saved; nothing is fetched."""

    reads_are_free = True

    def __init__(self, inbox: Path) -> None:
        self._collector = SavedPageCollector(inbox, jd_page_key)

    def available(self, url: str) -> bool:
        return self._collector.is_saved(url)

    async def open(self, url: str) -> CollectedPage:
        return await self._collector.open(url)


class LivePageCollector(Protocol):
    async def open(self, url: str, *, screenshot: bool = False) -> CollectedPage: ...


class LivePageSource:
    """Pages loaded now by the budgeted collector; restrictions pause automatic collection."""

    reads_are_free = False

    def __init__(self, collector: LivePageCollector, budget: DailyPageBudget) -> None:
        self._collector = collector
        self.budget = budget

    def available(self, url: str) -> bool:
        del url
        return True

    async def open(self, url: str) -> CollectedPage:
        return await self._collector.open(url)


async def read_pages(
    request: ShoppingRequest, source: PageSource, maximum_products: int
) -> tuple[list[PlatformSearchResult], dict[str, PlatformProductDetail]]:
    """Read recall search pages, then detail pages of the leading screened candidates."""

    search = JDSearchAdapter()
    results: list[PlatformSearchResult] = []
    for query in build_recall_queries(request):
        url = search.build_search_url(query)
        if source.available(url):
            page = await source.open(url)
            results.append(search.parse_search(query, page, maximum_candidates=100))
        if count_unique_candidates(results) >= MAXIMUM_RECALL_CANDIDATES:
            break
    screening = screen_candidates(request, results)
    details: dict[str, PlatformProductDetail] = {}
    adapter = JDDetailAdapter()
    # Saved pages cost nothing to read, so every saved shortlisted detail page is used to let the
    # comparison show same-brand siblings and catch mislabelled listings; live collection stays
    # within the budgeted leading candidates.
    readable = (
        screening.shortlisted if source.reads_are_free else screening.shortlisted[:maximum_products]
    )
    for item in readable:
        url = str(item.candidate.product_url)
        if not source.available(url):
            continue
        try:
            details[item.candidate.external_id] = adapter.parse_detail(
                item.candidate, await source.open(url)
            )
        except PlatformDetailParseError:
            continue
    return results, details


def _report(
    request: ShoppingRequest,
    results: list[PlatformSearchResult],
    details: dict[str, PlatformProductDetail],
    *,
    source: HdmiLink | None,
    maximum_products: int,
) -> ComparisonReport | None:
    if count_unique_candidates(results) == 0:
        return None
    return build_comparison(
        request,
        screen_candidates(request, results),
        details,
        source=source,
        maximum_products=maximum_products,
    )


def build_comparison_report(
    request: ShoppingRequest,
    inbox: Path,
    *,
    source: HdmiLink | None = None,
    maximum_products: int = 8,
) -> ComparisonReport | None:
    """Compare from saved pages; None when no recall search page is saved yet."""

    results, details = asyncio.run(read_pages(request, SavedPageSource(inbox), maximum_products))
    return _report(request, results, details, source=source, maximum_products=maximum_products)


async def build_live_comparison_report(
    request: ShoppingRequest,
    pages: LivePageSource,
    *,
    source: HdmiLink | None = None,
    maximum_products: int = 8,
) -> ComparisonReport | None:
    """Collect now within the budget; a platform restriction pauses automatic collection."""

    if not 1 <= maximum_products <= MAXIMUM_LIVE_DETAIL_PAGES:
        raise ValueError(f"live comparison opens at most {MAXIMUM_LIVE_DETAIL_PAGES} detail pages")
    try:
        results, details = await read_pages(request, pages, maximum_products)
    except PlatformAccessRestrictedError as error:
        if error.code == "jd_access_restricted":
            pages.budget.record_restriction()
        raise
    return _report(request, results, details, source=source, maximum_products=maximum_products)

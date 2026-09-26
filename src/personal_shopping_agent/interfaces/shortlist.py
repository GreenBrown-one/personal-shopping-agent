"""Search-page-only candidate shortlist: multi-query recall plus title screening.

This is the fastest useful answer the assisted mode can give: it needs only the saved search pages,
opens no product page, and states which facts come from unverified listing titles.
"""

import asyncio
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from personal_shopping_agent.domain import ShoppingRequest
from personal_shopping_agent.sourcing.browser.saved_pages import SavedPageCollector
from personal_shopping_agent.sourcing.discovery import PlatformSearchResult
from personal_shopping_agent.sourcing.platforms import JDSearchAdapter
from personal_shopping_agent.sourcing.platforms.jd import jd_page_key
from personal_shopping_agent.sourcing.recall import (
    ScreenedCandidate,
    build_recall_queries,
    screen_candidates,
)


def _candidate_payload(item: ScreenedCandidate) -> dict[str, Any]:
    candidate = item.candidate
    return {
        "external_id": candidate.external_id,
        "title": candidate.title,
        "displayed_price": None
        if candidate.displayed_price is None
        else str(candidate.displayed_price),
        "seller": candidate.seller_name,
        "url": str(candidate.product_url),
        "matched_queries": list(item.matched_queries),
        "title_signals": {signal.key: str(signal.value) for signal in item.signals},
        "confirmed_hard_requirements": item.confirmed_hard_requirements,
        "rejection_reasons": list(item.rejection_reasons),
    }


async def _collect(
    request: ShoppingRequest, collector: SavedPageCollector, maximum_candidates: int
) -> tuple[list[PlatformSearchResult], list[str], tuple[str, ...]]:
    adapter = JDSearchAdapter()
    queries = build_recall_queries(request)
    results: list[PlatformSearchResult] = []
    missing: list[str] = []
    for query in queries:
        url = adapter.build_search_url(query)
        if not collector.is_saved(url):
            missing.append(url)
            continue
        page = await collector.open(url)
        results.append(adapter.parse_search(query, page, maximum_candidates=maximum_candidates))
    return results, missing, queries


def build_shortlist(
    request: ShoppingRequest,
    inbox: Path,
    *,
    maximum_candidates: int = 60,
) -> Mapping[str, Any]:
    """Screen every saved recall search page for one request and describe what is missing."""

    collector = SavedPageCollector(inbox, jd_page_key)
    results, missing, queries = asyncio.run(_collect(request, collector, maximum_candidates))
    screening = screen_candidates(request, results)
    return {
        "command": "shortlist",
        "ok": bool(results),
        "evidence_note": (
            "Specifications and prices come from unverified search-listing titles and displayed "
            "(possibly subsidised) prices; confirm them on the product page before buying."
        ),
        "queries": list(queries),
        "missing_search_pages": missing,
        "shortlisted": [_candidate_payload(item) for item in screening.shortlisted],
        "rejected": [_candidate_payload(item) for item in screening.rejected],
    }

"""Plan which pages the user should save so the assisted pipeline can run without fetching."""

from collections.abc import Callable
from typing import Literal, Protocol

from pydantic import ConfigDict

from personal_shopping_agent.domain import JsonContractModel, ShoppingRequest
from personal_shopping_agent.sourcing.discovery import CollectedPage, PlatformSearchAdapter
from personal_shopping_agent.sourcing.recall import screen_candidates


class SavedPageIndex(Protocol):
    """Read-only view of the user's saved pages."""

    def is_saved(self, url: str) -> bool: ...

    async def open(self, url: str, *, screenshot: bool = False) -> CollectedPage: ...


class PageToSave(JsonContractModel):
    """One page the pipeline will read, and whether the user has saved it yet."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["search", "detail"]
    url: str
    saved: bool


class SavedPagePlan(JsonContractModel):
    """Pages to save, in the order the pipeline reads them."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    pages: tuple[PageToSave, ...]
    ready: bool
    instructions: str = (
        "Open each unsaved URL in your own browser and save it as 'Webpage, Complete' (.html) or "
        "'Webpage, Single File' (.mhtml) into data/inbox. Save the search page first; its "
        "results decide which product pages are needed."
    )


class SavedPagePlanner:
    """Derive the exact search and detail URLs the collection stage will request."""

    def __init__(
        self,
        index: SavedPageIndex,
        search_adapter: PlatformSearchAdapter,
        *,
        query_planner: Callable[[ShoppingRequest], tuple[str, ...]] | None = None,
    ) -> None:
        self._index = index
        self._search_adapter = search_adapter
        self._query_planner = query_planner

    async def plan_request(
        self,
        request: ShoppingRequest,
        *,
        maximum_candidates: int,
        maximum_details: int,
    ) -> SavedPagePlan:
        """Plan every recall search page, then the screened detail pages once all are saved."""

        if self._query_planner is None:
            return await self.plan(
                request.query,
                maximum_candidates=maximum_candidates,
                maximum_details=maximum_details,
            )
        queries = self._query_planner(request)
        search_pages = tuple(
            PageToSave(kind="search", url=url, saved=self._index.is_saved(url))
            for url in (self._search_adapter.build_search_url(query) for query in queries)
        )
        if not all(page.saved for page in search_pages):
            return SavedPagePlan(pages=search_pages, ready=False)
        results = [
            self._search_adapter.parse_search(
                query,
                await self._index.open(page.url),
                maximum_candidates=maximum_candidates,
            )
            for query, page in zip(queries, search_pages, strict=True)
        ]
        screening = screen_candidates(request, results)
        details = tuple(
            PageToSave(
                kind="detail",
                url=str(item.candidate.product_url),
                saved=self._index.is_saved(str(item.candidate.product_url)),
            )
            for item in screening.shortlisted[:maximum_details]
        )
        return SavedPagePlan(
            pages=(*search_pages, *details),
            ready=bool(details) and all(item.saved for item in details),
        )

    async def plan(
        self,
        query: str,
        *,
        maximum_candidates: int,
        maximum_details: int,
    ) -> SavedPagePlan:
        """List the search page, then (once it is saved) the product pages it leads to."""

        search_url = self._search_adapter.build_search_url(query)
        if not self._index.is_saved(search_url):
            return SavedPagePlan(
                pages=(PageToSave(kind="search", url=search_url, saved=False),), ready=False
            )
        page = await self._index.open(search_url)
        result = self._search_adapter.parse_search(
            query, page, maximum_candidates=maximum_candidates
        )
        details = tuple(
            PageToSave(
                kind="detail",
                url=str(candidate.product_url),
                saved=self._index.is_saved(str(candidate.product_url)),
            )
            for candidate in result.candidates[:maximum_details]
        )
        return SavedPagePlan(
            pages=(PageToSave(kind="search", url=search_url, saved=True), *details),
            ready=bool(details) and all(item.saved for item in details),
        )

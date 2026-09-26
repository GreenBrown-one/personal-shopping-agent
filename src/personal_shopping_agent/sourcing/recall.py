"""Multi-query candidate recall and title-signal screening before any detail page is opened.

One platform search ranks by sales and ads, so a narrow specification combination rarely reaches
the first few results. Recall therefore runs a few deterministic query variants derived from the
structured request, merges the results, and screens candidates on specifications *explicitly
stated in the listing title*. A title that states a value violating a hard requirement rejects the
candidate; a title that is silent never does, because a missing fact is not a failing fact.
Screening only orders which detail pages are worth opening; it never ranks products.
"""

import re
from collections.abc import Callable, Iterable
from decimal import Decimal
from typing import Literal

from pydantic import ConfigDict, Field

from personal_shopping_agent.domain import JsonContractModel, ShoppingCriterion, ShoppingRequest
from personal_shopping_agent.domain.measurements import (
    extract_hdmi_version,
    extract_refresh_rate,
    extract_vertical_resolution,
    measurement_for_criterion_key,
    plain_decimal,
)
from personal_shopping_agent.sourcing.discovery import PlatformCandidate, PlatformSearchResult

MAXIMUM_RECALL_QUERIES = 6
# Personal browsing scale: one person comparing products looks at roughly this many listings.
# Recall never keeps more unique candidates than this for one request, however many queries run.
MAXIMUM_RECALL_CANDIDATES = 100
Verdict = Literal["meets", "violates", "informational"]

_MONITOR_CATEGORY_TOKENS = ("monitor", "display", "显示器", "显示屏")
# Panel sizes sold under the everyday "24 / 27 / 32 inch" names.
_MONITOR_SIZE_STEPS = tuple(
    Decimal(value) for value in ("21.5", "23.8", "24", "24.5", "25", "27", "31.5", "32", "34")
)
_RESOLUTION_QUERY_LABELS = {Decimal("1080"): "1080P", Decimal("1440"): "2K", Decimal("2160"): "4K"}
_TITLE_SIZE = re.compile(r"(\d{2}(?:\.\d)?)\s*(?:英寸|寸|inch|\")", re.IGNORECASE)


def _extract_title_size(title: str) -> Decimal | None:
    # Titles that bundle several variants ("27英寸 … 23.8英寸") state no single size.
    sizes = {plain_decimal(Decimal(value)) for value in _TITLE_SIZE.findall(title)}
    return next(iter(sizes)) if len(sizes) == 1 else None


_TITLE_EXTRACTORS: dict[str, Callable[[str], Decimal | None]] = {
    "display_size": _extract_title_size,
    "refresh_rate": extract_refresh_rate,
    "vertical_resolution": extract_vertical_resolution,
    "hdmi_version": extract_hdmi_version,
}


class RecallModel(JsonContractModel):
    """Strict immutable base for recall contracts."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class TitleSignal(RecallModel):
    """One specification value stated verbatim in a listing title (unverified)."""

    key: str
    value: Decimal
    verdict: Verdict


class ScreenedCandidate(RecallModel):
    """A merged candidate with the queries that found it and its title-signal verdicts."""

    candidate: PlatformCandidate
    matched_queries: tuple[str, ...] = Field(min_length=1)
    signals: tuple[TitleSignal, ...] = ()
    rejection_reasons: tuple[str, ...] = ()

    @property
    def rejected(self) -> bool:
        return bool(self.rejection_reasons)

    @property
    def confirmed_hard_requirements(self) -> int:
        return sum(1 for signal in self.signals if signal.verdict == "meets")


class RecallScreening(RecallModel):
    """Merged recall outcome: candidates worth opening first, then those rejected by title."""

    queries: tuple[str, ...]
    shortlisted: tuple[ScreenedCandidate, ...]
    rejected: tuple[ScreenedCandidate, ...]


def is_monitor_request(request: ShoppingRequest) -> bool:
    """Return whether the declared category is a computer monitor."""

    category = request.category.casefold()
    return any(token in category for token in _MONITOR_CATEGORY_TOKENS)


def _criterion(request: ShoppingRequest, canonical_key: str) -> ShoppingCriterion | None:
    for criterion in request.criteria:
        definition = measurement_for_criterion_key(criterion.key)
        if definition is not None and definition.canonical_key == canonical_key:
            return criterion
    return None


def _decimal(value: object) -> Decimal | None:
    return value if isinstance(value, Decimal) else None


def _monitor_size_tokens(criterion: ShoppingCriterion | None) -> tuple[str, ...]:
    if criterion is None:
        return ()
    minimum = _decimal(criterion.minimum)
    maximum = _decimal(criterion.maximum)
    if minimum is None and maximum is None:
        minimum = maximum = _decimal(criterion.preferred)
        if minimum is None:
            return ()
    return tuple(
        f"{plain_decimal(size)}英寸"
        for size in _MONITOR_SIZE_STEPS
        if (minimum is None or size >= minimum) and (maximum is None or size <= maximum)
    )


def _minimum(request: ShoppingRequest, canonical_key: str) -> Decimal | None:
    criterion = _criterion(request, canonical_key)
    return None if criterion is None else _decimal(criterion.minimum)


def build_recall_queries(
    request: ShoppingRequest, *, maximum_queries: int = MAXIMUM_RECALL_QUERIES
) -> tuple[str, ...]:
    """Derive the original query plus deterministic monitor variants, deduplicated and capped."""

    if not 1 <= maximum_queries <= MAXIMUM_RECALL_QUERIES:
        raise ValueError(f"maximum_queries must be between 1 and {MAXIMUM_RECALL_QUERIES}")
    queries = [request.query]
    if is_monitor_request(request):
        resolution = _minimum(request, "vertical_resolution")
        resolution_label = (
            "" if resolution is None else _RESOLUTION_QUERY_LABELS.get(resolution, "")
        )
        hdmi = _minimum(request, "hdmi_version")
        hdmi_label = "" if hdmi is None else f"HDMI{hdmi}"
        refresh_label = "" if _criterion(request, "refresh_rate") is None else "高刷"
        for size in _monitor_size_tokens(_criterion(request, "display_size")):
            queries.append(f"{size} {resolution_label} {hdmi_label} 显示器")
        if hdmi_label:
            queries.append(f"{resolution_label} {refresh_label} {hdmi_label} 电竞显示器")
        if refresh_label:
            queries.append(f"{resolution_label} {refresh_label} 电竞显示器")
    unique = dict.fromkeys(" ".join(query.split()) for query in queries)
    return tuple(unique)[:maximum_queries]


def _verdict(criterion: ShoppingCriterion, value: Decimal) -> Verdict:
    if not criterion.hard_requirement:
        return "informational"
    minimum = _decimal(criterion.minimum)
    maximum = _decimal(criterion.maximum)
    if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
        return "violates"
    return "meets"


def title_signals(request: ShoppingRequest, title: str) -> tuple[TitleSignal, ...]:
    """Judge only values the title states explicitly against the request's numeric criteria."""

    signals: list[TitleSignal] = []
    for criterion in request.criteria:
        definition = measurement_for_criterion_key(criterion.key)
        extractor = None if definition is None else _TITLE_EXTRACTORS.get(definition.canonical_key)
        if definition is None or extractor is None:
            continue
        value = extractor(title)
        if value is not None:
            signals.append(
                TitleSignal(
                    key=definition.canonical_key, value=value, verdict=_verdict(criterion, value)
                )
            )
    return tuple(signals)


def count_unique_candidates(results: Iterable[PlatformSearchResult]) -> int:
    """Return how many distinct platform listings the given search results contain."""

    return len(
        {
            (candidate.platform, candidate.external_id)
            for result in results
            for candidate in result.candidates
        }
    )


def screen_candidates(
    request: ShoppingRequest,
    results: Iterable[PlatformSearchResult],
    *,
    maximum_candidates: int = MAXIMUM_RECALL_CANDIDATES,
) -> RecallScreening:
    """Merge search results by platform identity and order them by title evidence and price.

    At most ``maximum_candidates`` distinct listings are kept, in the order they were found.
    """

    if not 1 <= maximum_candidates <= MAXIMUM_RECALL_CANDIDATES:
        raise ValueError(f"maximum_candidates must be between 1 and {MAXIMUM_RECALL_CANDIDATES}")
    merged: dict[tuple[str, str], tuple[PlatformCandidate, list[str]]] = {}
    queries: list[str] = []
    for result in results:
        queries.append(result.query)
        for candidate in result.candidates:
            identity = (candidate.platform, candidate.external_id)
            if identity not in merged and len(merged) >= maximum_candidates:
                continue
            known, found_by = merged.get(identity, (candidate, []))
            # The same SKU can carry a short or a full title depending on the query; keep the
            # listing that states the most so screening sees every explicit fact.
            if len(candidate.title) > len(known.title):
                known = candidate
            merged[identity] = (known, found_by)
            if result.query not in found_by:
                found_by.append(result.query)

    ceiling = request.budget.stretch_maximum or request.budget.maximum
    screened: list[ScreenedCandidate] = []
    for candidate, found_by in merged.values():
        signals = title_signals(request, candidate.title)
        reasons = [
            f"title states {signal.key}={signal.value}, outside a hard requirement"
            for signal in signals
            if signal.verdict == "violates"
        ]
        price = candidate.displayed_price
        if price is not None and price > ceiling.amount:
            reasons.append(f"displayed price {price} exceeds budget ceiling {ceiling.amount}")
        screened.append(
            ScreenedCandidate(
                candidate=candidate,
                matched_queries=tuple(found_by),
                signals=signals,
                rejection_reasons=tuple(reasons),
            )
        )

    def order(item: ScreenedCandidate) -> tuple[int, int, Decimal]:
        price = item.candidate.displayed_price
        return (
            -item.confirmed_hard_requirements,
            -len(item.matched_queries),
            Decimal("Infinity") if price is None else price,
        )

    ordered = sorted(screened, key=order)
    return RecallScreening(
        queries=tuple(dict.fromkeys(queries)),
        shortlisted=tuple(item for item in ordered if not item.rejected),
        rejected=tuple(item for item in ordered if item.rejected),
    )

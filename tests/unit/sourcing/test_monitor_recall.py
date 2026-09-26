"""Monitor specification dimensions, multi-query recall, and the 2026 JD search card layout."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import TracebackType
from uuid import UUID

import pytest
from pydantic import HttpUrl

from personal_shopping_agent.domain import (
    Budget,
    Money,
    ShoppingCriterion,
    ShoppingRequest,
    ShoppingWorkflow,
    WorkflowEvent,
    WorkflowSnapshot,
    WorkflowState,
    WorkflowStateMachine,
)
from personal_shopping_agent.domain.measurements import (
    extract_hdmi_version,
    extract_refresh_rate,
    extract_vertical_resolution,
    measurement_for_criterion_key,
    normalize_measurement,
    plain_decimal,
)
from personal_shopping_agent.sourcing import (
    DetailObservation,
    NoCandidatesDiscoveredError,
    PlatformCandidate,
    PlatformProductDetail,
    PlatformSearchResult,
    SearchDetailCollectionService,
    SearchObservation,
)
from personal_shopping_agent.sourcing.assisted import SavedPagePlanner
from personal_shopping_agent.sourcing.platforms import JDSearchAdapter
from personal_shopping_agent.sourcing.recall import (
    MAXIMUM_RECALL_CANDIDATES,
    build_recall_queries,
    is_monitor_request,
    screen_candidates,
    title_signals,
)

NOW = datetime(2026, 9, 26, 14, 0, tzinfo=UTC)
FIXTURE_2026 = Path(__file__).parents[2] / "fixtures" / "jd" / "search_results_2026.html"


def monitor_request(*extra: ShoppingCriterion, stretch: str | None = "1300") -> ShoppingRequest:
    return ShoppingRequest(
        query="24寸 2K 高刷 HDMI2.1 显示器",
        category="显示器",
        budget=Budget(
            maximum=Money(amount=Decimal("1000")),
            stretch_maximum=None if stretch is None else Money(amount=Decimal(stretch)),
        ),
        region="甘肃省兰州市",
        criteria=(
            ShoppingCriterion(
                key="display_size",
                hard_requirement=True,
                minimum=Decimal("23.8"),
                maximum=Decimal("24.5"),
                unit="inch",
            ),
            ShoppingCriterion(
                key="refresh_rate", hard_requirement=True, minimum=Decimal("201"), unit="Hz"
            ),
            ShoppingCriterion(
                key="vertical_resolution",
                hard_requirement=True,
                minimum=Decimal("1440"),
                maximum=Decimal("1440"),
                unit="p",
            ),
            ShoppingCriterion(
                key="hdmi_version", hard_requirement=True, minimum=Decimal("2.1"), unit="version"
            ),
            *extra,
        ),
        created_at=NOW,
    )


def listing(external_id: str, title: str, price: str | None) -> PlatformCandidate:
    return PlatformCandidate(
        platform="jd",
        external_id=external_id,
        title=title,
        product_url=HttpUrl(f"https://item.jd.com/{external_id}.html"),
        displayed_price=None if price is None else Decimal(price),
    )


def search(query: str, *candidates: PlatformCandidate) -> PlatformSearchResult:
    return PlatformSearchResult(
        platform="jd",
        query=query,
        source_url=HttpUrl("https://search.jd.com/Search?keyword=x"),
        captured_at=NOW,
        candidates=candidates,
    )


# --- specification dimensions ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "refresh", "lines", "hdmi"),
    [
        ("KTC24.5英寸2K 320Hz 满血HDMI2.1", "320", "1440", "2.1"),
        ("飞利浦 24.5英寸 2K300Hz 火箭炮", "300", "1440", None),
        ("240Hz(超频260Hz)", "240", None, None),
        ("2560\u00d71440", None, "1440", None),
        ("3840x2160 4K", None, "2160", None),
        ("1920*1080 FHD", None, "1080", None),
        ("UHD 144.5 赫兹", "144.5", "2160", None),
        ("HDMI2.0\u00d72、DP1.4、HDMI 2.1", None, None, "2.1"),
        ("12K 无关文本", None, None, None),
    ],
)
def test_monitor_extractors_read_only_explicit_values(
    raw: str, refresh: str | None, lines: str | None, hdmi: str | None
) -> None:
    def expected(value: str | None) -> Decimal | None:
        return None if value is None else Decimal(value)

    assert extract_refresh_rate(raw) == expected(refresh)
    assert extract_vertical_resolution(raw) == expected(lines)
    assert extract_hdmi_version(raw) == expected(hdmi)


def test_plain_decimal_avoids_exponent_notation() -> None:
    assert str(plain_decimal(Decimal("300"))) == "300"
    assert str(plain_decimal(Decimal("24.50"))) == "24.5"


@pytest.mark.parametrize(
    ("key", "canonical", "raw", "value"),
    [
        ("刷新率", "refresh_rate", "240Hz", "240"),
        ("最佳分辨率", "vertical_resolution", "2560*1440", "1440"),
        ("接口", "hdmi_version", "HDMI2.1\u00d72, DP1.4", "2.1"),
        ("尺寸", "display_size", "24.5寸", "24.5"),
    ],
)
def test_platform_specification_keys_normalize_through_the_catalog(
    key: str, canonical: str, raw: str, value: str
) -> None:
    definition = measurement_for_criterion_key(key)

    assert definition is not None
    assert definition.canonical_key == canonical
    assert normalize_measurement(raw, definition) == Decimal(value)


# --- query recall ---------------------------------------------------------------------------


def test_monitor_request_expands_into_size_feature_and_refresh_queries() -> None:
    request = monitor_request()

    assert is_monitor_request(request)
    assert build_recall_queries(request) == (
        "24寸 2K 高刷 HDMI2.1 显示器",
        "23.8英寸 2K HDMI2.1 显示器",
        "24英寸 2K HDMI2.1 显示器",
        "24.5英寸 2K HDMI2.1 显示器",
        "2K 高刷 HDMI2.1 电竞显示器",
        "2K 高刷 电竞显示器",
    )
    assert build_recall_queries(request, maximum_queries=2) == (
        "24寸 2K 高刷 HDMI2.1 显示器",
        "23.8英寸 2K HDMI2.1 显示器",
    )


@pytest.mark.parametrize("maximum_queries", [0, 7])
def test_recall_query_count_is_bounded(maximum_queries: int) -> None:
    with pytest.raises(ValueError, match="maximum_queries"):
        build_recall_queries(monitor_request(), maximum_queries=maximum_queries)


def test_non_monitor_requests_keep_their_single_query() -> None:
    request = monitor_request().model_copy(update={"category": "smartphone"})

    assert not is_monitor_request(request)
    assert build_recall_queries(request) == ("24寸 2K 高刷 HDMI2.1 显示器",)


def test_monitor_size_queries_follow_preferred_or_open_bounds() -> None:
    preferred_only = ShoppingRequest(
        query="显示器",
        category="monitor",
        budget=Budget(maximum=Money(amount=Decimal("2000"))),
        criteria=(ShoppingCriterion(key="屏幕尺寸", preferred=Decimal("27"), unit="inch"),),
    )
    open_upper = preferred_only.model_copy(
        update={
            "criteria": (
                ShoppingCriterion(key="display_size", minimum=Decimal("32"), unit="inch"),
                ShoppingCriterion(key="refresh_rate", minimum=Decimal("144"), unit="Hz"),
                ShoppingCriterion(key="vertical_resolution", minimum=Decimal("1200"), unit="p"),
            )
        }
    )
    unbounded = preferred_only.model_copy(
        update={"criteria": (ShoppingCriterion(key="display_size", unit="inch"),)}
    )

    assert build_recall_queries(preferred_only) == ("显示器", "27英寸 显示器")
    assert build_recall_queries(open_upper) == (
        "显示器",
        "32英寸 显示器",
        "34英寸 显示器",
        "高刷 电竞显示器",
    )
    no_size = preferred_only.model_copy(update={"criteria": ()})

    assert build_recall_queries(unbounded) == ("显示器",)
    assert build_recall_queries(no_size) == ("显示器",)


# --- title screening ------------------------------------------------------------------------


def test_title_signals_judge_only_stated_values_and_skip_other_keys() -> None:
    request = monitor_request(
        ShoppingCriterion(key="weight", maximum=Decimal("5000"), unit="g"),
        ShoppingCriterion(key="panel", preferred="IPS"),
    )
    soft = request.model_copy(
        update={
            "criteria": (ShoppingCriterion(key="refresh_rate", minimum=Decimal("201"), unit="Hz"),)
        }
    )

    signals = title_signals(request, "KTC 27英寸 2K 180Hz 显示器")

    assert [(s.key, s.value, s.verdict) for s in signals] == [
        ("display_size", Decimal("27"), "violates"),
        ("refresh_rate", Decimal("180"), "violates"),
        ("vertical_resolution", Decimal("1440"), "meets"),
    ]
    assert [s.verdict for s in title_signals(soft, "180Hz")] == ["informational"]
    bundled = title_signals(request, "拓谱申24.5英寸540Hz 显示器 GX218F 23.8英寸2k180hz")
    assert "display_size" not in [signal.key for signal in bundled]


def test_screening_merges_queries_rejects_stated_violations_and_orders_by_evidence() -> None:
    request = monitor_request()
    full = listing("1", "迅龙 24.5英寸 2K 320Hz HDMI2.1", "1034.1")
    silent = listing("2", "HKC 2K 300Hz超高刷电竞显示器", "1153.8")
    short_title = listing("2", "HKC 2K 300Hz", "1153.8")
    cheap_unknown = listing("3", "某品牌 显示器", None)
    low_refresh = listing("4", "24.5英寸 2K 180Hz HDMI2.1", "699")
    too_expensive = listing("5", "24.5英寸 2K 360Hz HDMI2.1", "1899")

    screening = screen_candidates(
        request,
        (
            search("a", full, short_title, low_refresh),
            search("c", silent),
            search("b", full, cheap_unknown, too_expensive),
            search("a", short_title),
        ),
    )

    assert screening.queries == ("a", "c", "b")
    assert screening.shortlisted[1].candidate.title == "HKC 2K 300Hz超高刷电竞显示器"
    assert [item.candidate.external_id for item in screening.shortlisted] == ["1", "2", "3"]
    assert screening.shortlisted[0].matched_queries == ("a", "b")
    assert screening.shortlisted[0].confirmed_hard_requirements == 4
    assert [item.candidate.external_id for item in screening.rejected] == ["5", "4"]
    assert screening.rejected[0].rejection_reasons == (
        "displayed price 1899 exceeds budget ceiling 1300",
    )
    assert screening.rejected[1].rejected
    assert "refresh_rate=180" in screening.rejected[1].rejection_reasons[0]


def test_screening_uses_normal_budget_without_stretch() -> None:
    screening = screen_candidates(
        monitor_request(stretch=None), (search("q", listing("1", "显示器", "1100")),)
    )

    assert screening.rejected[0].rejection_reasons == (
        "displayed price 1100 exceeds budget ceiling 1000",
    )


# --- 2026 JD search page --------------------------------------------------------------------


class FixturePage:
    final_url = HttpUrl("https://search.jd.com/Search?keyword=monitor&enc=utf-8")
    html = FIXTURE_2026.read_text(encoding="utf-8")
    captured_at = NOW


def test_jd_2026_cards_parse_title_price_seller_and_derived_item_url() -> None:
    result = JDSearchAdapter().parse_search("monitor", FixturePage(), maximum_candidates=10)

    assert [
        (item.external_id, item.title, item.displayed_price, item.seller_name)
        for item in result.candidates
    ] == [
        (
            "100356493626",
            "AMZFAST24.5英寸2K 320Hz FastIPS高刷显示器 HDMI2.1 10bit 迅龙G25F6B Pro",
            Decimal("1034.1"),
            "AMZFAST京东自营旗舰店",
        ),
        ("100376160608", "24.5英寸2K 360Hz电竞显示器", Decimal("1389.6"), "KOORUI京东自营旗舰店"),
        ("100299962789", "HKC 2K 300Hz超高刷电竞显示器", Decimal("1153.8"), None),
        ("100200000001", "示例 24.5英寸 1080P 180Hz 电竞显示器 HDMI2.0", Decimal("599"), None),
    ]
    assert str(result.candidates[0].product_url) == "https://item.jd.com/100356493626.html"


def test_jd_2026_screening_end_to_end_on_fixture() -> None:
    result = JDSearchAdapter().parse_search("monitor", FixturePage(), maximum_candidates=10)

    screening = screen_candidates(monitor_request(), (result,))

    assert [item.candidate.external_id for item in screening.shortlisted] == [
        "100356493626",
        "100299962789",
    ]
    # 360Hz KOORUI meets every stated spec but its price is above the stretch ceiling.
    assert [item.candidate.external_id for item in screening.rejected] == [
        "100376160608",
        "100200000001",
    ]


# --- collection and assisted planning -------------------------------------------------------


def monitor_snapshot() -> WorkflowSnapshot:
    request = monitor_request()
    workflow, events = WorkflowStateMachine().initialize(request.id, occurred_at=NOW)
    return WorkflowSnapshot(request=request, workflow=workflow, events=events)


class QueryDiscovery:
    def __init__(self, by_query: dict[str, tuple[PlatformCandidate, ...]]) -> None:
        self.by_query = by_query
        self.calls: list[str] = []

    async def discover(
        self, query: str, *, maximum_candidates: int = 20, screenshot: bool = False
    ) -> PlatformSearchResult:
        del maximum_candidates, screenshot
        self.calls.append(query)
        return search(query, *self.by_query.get(query, ()))


class RecordingDetails:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def collect(
        self, candidate: PlatformCandidate, *, screenshot: bool = False
    ) -> PlatformProductDetail:
        del screenshot
        self.calls.append(candidate.external_id)
        return PlatformProductDetail(
            platform=candidate.platform,
            external_id=candidate.external_id,
            title=candidate.title,
            product_url=candidate.product_url,
            captured_at=NOW,
            brand="Example",
            model=candidate.external_id,
            seller_name="Example 京东自营旗舰店",
            displayed_price=candidate.displayed_price,
        )


class MemoryUnitOfWork:
    def __init__(self, snapshot: WorkflowSnapshot) -> None:
        self.snapshot = snapshot
        self.searches: list[SearchObservation] = []
        self.details: list[DetailObservation] = []
        self.committed = False

    def __enter__(self) -> "MemoryUnitOfWork":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        del exc_type, exc_value, traceback

    def get_snapshot(self, workflow_id: UUID) -> WorkflowSnapshot:
        assert workflow_id == self.snapshot.workflow.id
        return self.snapshot

    def add_search_observation(self, observation: SearchObservation) -> None:
        self.searches.append(observation)

    def add_detail_observation(self, observation: DetailObservation) -> None:
        self.details.append(observation)

    def save_transition(
        self, workflow: ShoppingWorkflow, event: WorkflowEvent, *, expected_revision: int
    ) -> None:
        del workflow, event, expected_revision

    def commit(self) -> None:
        self.committed = True


def test_collection_runs_every_recall_query_and_opens_screened_candidates_first() -> None:
    snapshot = monitor_snapshot()
    queries = build_recall_queries(snapshot.request, maximum_queries=2)
    discovery = QueryDiscovery(
        {
            queries[0]: (
                listing("9", "24.5英寸 2K 180Hz", "700"),
                listing("2", "HKC 2K 300Hz", "1150"),
            ),
            queries[1]: (listing("1", "24.5英寸 2K 320Hz HDMI2.1", "1034"),),
        }
    )
    details = RecordingDetails()
    unit_of_work = MemoryUnitOfWork(snapshot)
    service = SearchDetailCollectionService(
        discovery,
        details,
        lambda: unit_of_work,
        clock=lambda: NOW,
        query_planner=lambda request: build_recall_queries(request, maximum_queries=2),
    )

    result = asyncio.run(service.collect(snapshot.workflow.id, maximum_details=5))

    assert discovery.calls == list(queries)
    assert details.calls == ["1", "2"]
    assert unit_of_work.searches == [
        result.search_observation,
        *result.additional_search_observations,
    ]
    assert len(unit_of_work.searches) == 2
    assert unit_of_work.committed
    assert result.snapshot.workflow.state is WorkflowState.CANDIDATES_DISCOVERED


def test_collection_stops_when_screening_rejects_every_candidate() -> None:
    snapshot = monitor_snapshot()
    discovery = QueryDiscovery({snapshot.request.query: (listing("9", "27英寸 1080P", "500"),)})
    unit_of_work = MemoryUnitOfWork(snapshot)
    service = SearchDetailCollectionService(
        discovery,
        RecordingDetails(),
        lambda: unit_of_work,
        query_planner=lambda request: (request.query,),
    )

    with pytest.raises(NoCandidatesDiscoveredError):
        asyncio.run(service.collect(snapshot.workflow.id))
    assert not unit_of_work.committed


class SavedIndex:
    def __init__(self, pages: dict[str, str]) -> None:
        self.pages = pages

    def is_saved(self, url: str) -> bool:
        return url in self.pages

    async def open(self, url: str, *, screenshot: bool = False) -> FixturePage:
        del screenshot
        page = FixturePage()
        page.final_url = HttpUrl(url)
        page.html = self.pages[url]
        return page


def test_assisted_planner_lists_every_recall_search_then_screened_details() -> None:
    adapter = JDSearchAdapter()
    request = monitor_request()
    queries = build_recall_queries(request, maximum_queries=2)
    search_urls = [adapter.build_search_url(query) for query in queries]
    html = FIXTURE_2026.read_text(encoding="utf-8")
    planner = SavedPagePlanner(
        SavedIndex({search_urls[0]: html}),
        adapter,
        query_planner=lambda item: build_recall_queries(item, maximum_queries=2),
    )

    pending = asyncio.run(planner.plan_request(request, maximum_candidates=10, maximum_details=2))

    assert [(page.kind, page.url, page.saved) for page in pending.pages] == [
        ("search", search_urls[0], True),
        ("search", search_urls[1], False),
    ]
    assert not pending.ready

    detail_url = "https://item.jd.com/100356493626.html"
    planner = SavedPagePlanner(
        SavedIndex({search_urls[0]: html, search_urls[1]: html, detail_url: "<html></html>"}),
        adapter,
        query_planner=lambda item: build_recall_queries(item, maximum_queries=2),
    )
    planned = asyncio.run(planner.plan_request(request, maximum_candidates=10, maximum_details=2))

    assert [(page.kind, page.url, page.saved) for page in planned.pages[2:]] == [
        ("detail", detail_url, True),
        ("detail", "https://item.jd.com/100299962789.html", False),
    ]
    assert not planned.ready


def test_assisted_planner_without_recall_keeps_single_query_plan() -> None:
    adapter = JDSearchAdapter()
    request = monitor_request()
    planner = SavedPagePlanner(SavedIndex({}), adapter)

    plan = asyncio.run(planner.plan_request(request, maximum_candidates=5, maximum_details=1))

    assert [page.url for page in plan.pages] == [adapter.build_search_url(request.query)]


def test_assisted_planner_without_recall_reads_saved_search_for_details() -> None:
    adapter = JDSearchAdapter()
    request = monitor_request()
    search_url = adapter.build_search_url(request.query)
    planner = SavedPagePlanner(
        SavedIndex({search_url: FIXTURE_2026.read_text(encoding="utf-8")}), adapter
    )

    plan = asyncio.run(planner.plan_request(request, maximum_candidates=5, maximum_details=1))

    assert [(page.kind, page.url) for page in plan.pages] == [
        ("search", search_url),
        ("detail", "https://item.jd.com/100356493626.html"),
    ]


def test_screening_keeps_at_most_a_person_scale_candidate_set() -> None:
    first = search("a", *(listing(str(1000 + n), f"显示器 {n}", "900") for n in range(80)))
    second = search("b", *(listing(str(1060 + n), f"显示器 {n}", "900") for n in range(40)))

    screening = screen_candidates(monitor_request(), (first, second))
    small = screen_candidates(monitor_request(), (first,), maximum_candidates=3)

    kept = {item.candidate.external_id for item in (*screening.shortlisted, *screening.rejected)}
    assert len(kept) == MAXIMUM_RECALL_CANDIDATES
    assert "1099" in kept and "1100" not in kept
    assert len(small.shortlisted) == 3


@pytest.mark.parametrize("maximum_candidates", [0, MAXIMUM_RECALL_CANDIDATES + 1])
def test_screening_candidate_limit_is_bounded(maximum_candidates: int) -> None:
    with pytest.raises(ValueError, match="maximum_candidates"):
        screen_candidates(monitor_request(), (), maximum_candidates=maximum_candidates)


def test_collection_stops_searching_once_the_candidate_cap_is_reached() -> None:
    snapshot = monitor_snapshot()
    queries = build_recall_queries(snapshot.request)
    discovery = QueryDiscovery(
        {
            queries[0]: tuple(
                listing(str(2000 + n), f"24.5英寸 2K 320Hz {n}", "999") for n in range(60)
            ),
            queries[1]: tuple(
                listing(str(3000 + n), f"24.5英寸 2K 320Hz {n}", "999") for n in range(60)
            ),
        }
    )
    unit_of_work = MemoryUnitOfWork(snapshot)
    service = SearchDetailCollectionService(
        discovery,
        RecordingDetails(),
        lambda: unit_of_work,
        query_planner=build_recall_queries,
    )

    asyncio.run(service.collect(snapshot.workflow.id, maximum_candidates=100, maximum_details=1))

    assert discovery.calls == list(queries[:2])

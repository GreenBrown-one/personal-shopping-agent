"""Daily page budget, restriction cooldown and the budgeted collector."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import HttpUrl

from personal_shopping_agent.sourcing.browser.access import PageAccessRestrictedError
from personal_shopping_agent.sourcing.browser.budget import (
    BudgetedCollector,
    DailyPageBudget,
    PageBudgetError,
)
from personal_shopping_agent.sourcing.browser.policy import NavigationPolicyError


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 9, 26, 10, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


class Page:
    final_url = HttpUrl("https://item.jd.com/1.html")
    html = "<html></html>"
    captured_at = datetime(2026, 9, 26, tzinfo=UTC)
    status_code = 200


class Inner:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls = 0

    async def open(self, url: str, *, screenshot: bool = False) -> Page:
        del url, screenshot
        self.calls += 1
        if self.error is not None:
            raise self.error
        return Page()


def budget(tmp_path: Path, clock: Clock, limit: int = 2) -> DailyPageBudget:
    return DailyPageBudget(tmp_path / "state" / "budget.json", daily_limit=limit, clock=clock)


def test_daily_limit_counts_pages_and_resets_the_next_day(tmp_path: Path) -> None:
    clock = Clock()
    ledger = budget(tmp_path, clock)

    ledger.consume()
    ledger.consume()
    assert ledger.remaining() == 0
    with pytest.raises(PageBudgetError) as error:
        ledger.consume()
    assert error.value.code == "daily_page_budget_exhausted"

    clock.now += timedelta(days=1)
    assert ledger.remaining() == 2
    ledger.consume()


def test_restriction_pauses_until_cooldown_ends(tmp_path: Path) -> None:
    clock = Clock()
    ledger = budget(tmp_path, clock, limit=10)

    ledger.record_restriction()
    with pytest.raises(PageBudgetError) as error:
        ledger.consume()
    assert error.value.code == "automatic_collection_paused"

    clock.now += timedelta(hours=24, minutes=1)
    ledger.consume()
    assert ledger.remaining() == 9


def test_corrupt_ledger_starts_fresh_and_limits_are_bounded(tmp_path: Path) -> None:
    clock = Clock()
    ledger = budget(tmp_path, clock)
    path = tmp_path / "state" / "budget.json"
    path.parent.mkdir()
    path.write_text("not json", encoding="utf-8")

    assert ledger.remaining() == 2
    with pytest.raises(ValueError, match="daily_limit"):
        DailyPageBudget(path, daily_limit=0)


def test_ledger_refuses_a_non_private_location(tmp_path: Path) -> None:
    clock = Clock()
    blocker = tmp_path / "state"
    blocker.write_text("a file, not a directory", encoding="utf-8")

    with pytest.raises(PageBudgetError) as error:
        budget(tmp_path, clock).consume()
    assert error.value.code == "budget_file_not_private"


def test_budgeted_collector_counts_and_pauses_on_restrictions(tmp_path: Path) -> None:
    clock = Clock()
    ledger = budget(tmp_path, clock, limit=10)

    ok = BudgetedCollector(Inner(), ledger)
    asyncio.run(ok.open("https://item.jd.com/1.html"))
    assert ledger.remaining() == 9

    other_policy_error = BudgetedCollector(
        Inner(NavigationPolicyError("host_not_allowed", "no")), ledger
    )
    with pytest.raises(NavigationPolicyError):
        asyncio.run(other_policy_error.open("https://item.jd.com/1.html"))
    ledger.consume()

    for error in (
        PageAccessRestrictedError("http_forbidden", "403", status_code=403),
        NavigationPolicyError("sign_in_required", "sign in"),
    ):
        clock.now += timedelta(days=2)
        restricted = BudgetedCollector(Inner(error), ledger)
        with pytest.raises(type(error)):
            asyncio.run(restricted.open("https://item.jd.com/1.html"))
        with pytest.raises(PageBudgetError):
            ledger.consume()

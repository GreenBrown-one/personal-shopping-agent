"""`compare --live` and `login jd --chrome` with fake browsers; no network is used."""

# ruff: noqa: RUF001 -- Chinese page and report text intentionally uses full-width punctuation.

import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import HttpUrl

from personal_shopping_agent.domain import Budget, Money, ShoppingCriterion, ShoppingRequest
from personal_shopping_agent.interfaces import cli
from personal_shopping_agent.interfaces.cli import main
from personal_shopping_agent.interfaces.compare import (
    LivePageSource,
    build_live_comparison_report,
)
from personal_shopping_agent.sourcing.browser import (
    BrowserManager,
    BrowserManagerError,
    NavigationPolicyError,
    PageAccessSettings,
)
from personal_shopping_agent.sourcing.browser.budget import (
    BudgetedCollector,
    DailyPageBudget,
    PageBudgetError,
)

FIXTURES = Path(__file__).parents[2] / "fixtures" / "jd"
SEARCH = (FIXTURES / "search_results_2026.html").read_text(encoding="utf-8")
DETAIL = (FIXTURES / "product_detail_2026.html").read_text(encoding="utf-8")
NOW = datetime(2026, 9, 26, 20, 0, tzinfo=UTC)


class Page:
    def __init__(self, url: str, html: str) -> None:
        self.final_url = HttpUrl(url)
        self.html = html
        self.captured_at = NOW
        self.status_code = 200


class FakeBrowser:
    def __init__(self, *, search_html: str = SEARCH, error: Exception | None = None) -> None:
        self.search_html = search_html
        self.error = error
        self.opened: list[str] = []
        self.started = False
        self.closed = False

    async def start(self) -> None:
        self.started = True

    async def close(self) -> None:
        self.closed = True

    async def open(self, url: str, *, screenshot: bool = False) -> Page:
        del screenshot
        if self.error is not None:
            raise self.error
        self.opened.append(url)
        return Page(url, self.search_html if "search.jd.com" in url else DETAIL)


def request() -> ShoppingRequest:
    return ShoppingRequest(
        query="24寸 2K 高刷 显示器",
        category="显示器",
        budget=Budget(
            maximum=Money(amount=Decimal("1000")), stretch_maximum=Money(amount=Decimal("1300"))
        ),
        criteria=(
            ShoppingCriterion(
                key="refresh_rate", hard_requirement=True, minimum=Decimal("201"), unit="Hz"
            ),
        ),
    )


@pytest.fixture
def workdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(cli, "LIVE_BUDGET_FILE", tmp_path / "state" / "budget.json")
    monkeypatch.setattr(cli, "LIVE_ACCESS_SETTINGS", PageAccessSettings(minimum_interval_seconds=0))
    path = tmp_path / "request.json"
    path.write_text(request().model_dump_json(), encoding="utf-8")
    return tmp_path


def test_live_compare_collects_within_budget_and_renders(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    browser = FakeBrowser()

    code = main(
        ["compare", str(workdir / "request.json"), "--live", "--max-products", "2"],
        live_browser_factory=lambda: browser,
    )

    out = capsys.readouterr().out
    assert code == 0 and out.startswith("# 商品对比：")
    assert browser.started and browser.closed
    assert sum("item.jd.com" in url for url in browser.opened) == 2
    ledger = json.loads((workdir / "state" / "budget.json").read_text(encoding="utf-8"))
    assert ledger["pages"] == len(browser.opened)


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (BrowserManagerError("no chrome"), "browser_unavailable"),
        (NavigationPolicyError("sign_in_required", "login"), "sign_in_required"),
    ],
)
def test_live_compare_reports_browser_problems(
    workdir: Path, capsys: pytest.CaptureFixture[str], error: Exception, code: str
) -> None:
    exit_code = main(
        ["compare", str(workdir / "request.json"), "--live"],
        live_browser_factory=lambda: FakeBrowser(error=error),
    )

    assert exit_code == 2
    assert json.loads(capsys.readouterr().out)["error_code"] == code


def test_live_compare_rejects_too_many_detail_pages(
    workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    exit_code = main(
        ["compare", str(workdir / "request.json"), "--live", "--max-products", "11"],
        live_browser_factory=FakeBrowser,
    )

    assert exit_code == 2
    assert json.loads(capsys.readouterr().out)["error_code"] == "invalid_max_products"


def test_restriction_page_pauses_automatic_collection(tmp_path: Path) -> None:
    ledger = DailyPageBudget(tmp_path / "budget.json")
    browser = FakeBrowser(search_html="<html>抱歉由于访问频繁导致无法搜索</html>")

    with pytest.raises(Exception, match="human verification"):
        asyncio.run(build_live_comparison_report(request(), LivePageSource(browser, ledger)))
    with pytest.raises(Exception, match="paused"):
        ledger.consume()


def test_live_compare_without_results_returns_none(tmp_path: Path) -> None:
    ledger = DailyPageBudget(tmp_path / "budget.json")

    report = asyncio.run(
        build_live_comparison_report(
            request(), LivePageSource(FakeBrowser(search_html="<html></html>"), ledger)
        )
    )

    assert report is None


def test_login_chrome_uses_the_chrome_profile_browser(
    capsys: pytest.CaptureFixture[str],
) -> None:
    chrome = FakeBrowser()
    default = FakeBrowser()

    code = main(
        ["login", "jd", "--chrome"],
        sign_in_browser_factory=lambda: default,
        chrome_sign_in_browser_factory=lambda: chrome,
        wait_for_user=lambda: None,
    )

    assert code == 0 and chrome.started and not default.started
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_browser_factories_use_the_dedicated_chrome_profile() -> None:
    live = cli.create_live_browser()
    sign_in = cli.create_sign_in_browser(chrome=True)
    assert isinstance(live, BrowserManager) and isinstance(sign_in, BrowserManager)

    assert live.settings.channel == "chrome" and not live.settings.headless
    assert "item.jd.com" in live.settings.scroll_hosts
    assert sign_in.settings.profile_directory == cli.CHROME_PROFILE_DIRECTORY


def _cards(count: int) -> str:
    return "".join(
        f'<div class="plugin_goodsCardWrapper" data-sku="{200000 + n}">'
        f'<div class="_goods_title_container_a"><span title="示例 24.5英寸 2K {200 + n}Hz">t</span>'
        f'</div><span class="_price_a">¥999</span></div>'
        for n in range(count)
    )


def test_live_recall_stops_after_a_person_scale_candidate_set(tmp_path: Path) -> None:
    browser = FakeBrowser(search_html=f"<html>{_cards(100)}</html>")

    asyncio.run(
        build_live_comparison_report(
            request(),
            LivePageSource(browser, DailyPageBudget(tmp_path / "b.json")),
            maximum_products=1,
        )
    )

    assert sum("search.jd.com" in url for url in browser.opened) == 1


def test_live_detail_page_cap_and_budget_exhaustion(tmp_path: Path) -> None:
    ledger = DailyPageBudget(tmp_path / "b.json", daily_limit=1)
    pages = LivePageSource(BudgetedCollector(FakeBrowser(), ledger), ledger)

    with pytest.raises(ValueError, match="at most 10"):
        asyncio.run(build_live_comparison_report(request(), pages, maximum_products=11))
    with pytest.raises(PageBudgetError) as error:
        asyncio.run(build_live_comparison_report(request(), pages, maximum_products=1))
    assert error.value.code == "daily_page_budget_exhausted"
    assert ledger.remaining() == 0

"""`shortlist` screens saved search pages with multi-query recall; nothing is fetched."""

import json
from decimal import Decimal
from pathlib import Path

import pytest

from personal_shopping_agent.domain import Budget, Money, ShoppingCriterion, ShoppingRequest
from personal_shopping_agent.infrastructure.settings import INBOX_DIR_ENV
from personal_shopping_agent.interfaces.cli import main
from personal_shopping_agent.sourcing.platforms import JDSearchAdapter
from personal_shopping_agent.sourcing.recall import build_recall_queries

FIXTURE = Path(__file__).parents[2] / "fixtures" / "jd" / "search_results_2026.html"


def write_request(tmp_path: Path) -> tuple[Path, ShoppingRequest]:
    request = ShoppingRequest(
        query="24寸 2K 高刷 HDMI2.1 显示器",
        category="显示器",
        budget=Budget(
            maximum=Money(amount=Decimal("1000")),
            stretch_maximum=Money(amount=Decimal("1300")),
        ),
        criteria=(
            ShoppingCriterion(
                key="refresh_rate", hard_requirement=True, minimum=Decimal("201"), unit="Hz"
            ),
            ShoppingCriterion(
                key="hdmi_version", hard_requirement=True, minimum=Decimal("2.1"), unit="version"
            ),
        ),
    )
    path = tmp_path / "request.json"
    path.write_text(request.model_dump_json(), encoding="utf-8")
    return path, request


def private_inbox(tmp_path: Path) -> Path:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    inbox.chmod(0o700)
    return inbox


def save_search(inbox: Path, query: str, name: str) -> None:
    url = JDSearchAdapter().build_search_url(query)
    html = FIXTURE.read_text(encoding="utf-8")
    page = inbox / name
    page.write_text(f"<!-- saved from url=({len(url):04d}){url} -->\n{html}", encoding="utf-8")
    page.chmod(0o600)


def test_shortlist_screens_saved_pages_and_names_missing_ones(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    request_path, request = write_request(tmp_path)
    inbox = private_inbox(tmp_path)
    queries = build_recall_queries(request)
    save_search(inbox, queries[0], "first.html")

    exit_code = main(["shortlist", str(request_path)], environment={INBOX_DIR_ENV: str(inbox)})

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert payload["ok"] is True
    assert payload["queries"] == list(queries)
    assert payload["missing_search_pages"] == [
        JDSearchAdapter().build_search_url(query) for query in queries[1:]
    ]
    first = payload["shortlisted"][0]
    assert first["external_id"] == "100356493626"
    assert first["displayed_price"] == "1034.1"
    assert first["title_signals"] == {"refresh_rate": "320", "hdmi_version": "2.1"}
    assert first["confirmed_hard_requirements"] == 2
    unpriced = [item for item in payload["rejected"] if item["displayed_price"] is None]
    assert unpriced == []
    assert {item["external_id"] for item in payload["rejected"]} == {
        "100376160608",
        "100200000001",
    }


def test_shortlist_without_any_saved_page_is_not_ok(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    request_path, _ = write_request(tmp_path)
    inbox = private_inbox(tmp_path)

    exit_code = main(["shortlist", str(request_path), "--inbox", str(inbox)])

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 1
    assert payload["ok"] is False
    assert payload["shortlisted"] == []


def test_shortlist_rejects_an_invalid_request_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")

    assert main(["shortlist", str(bad), "--inbox", str(tmp_path)]) == 2
    assert json.loads(capsys.readouterr().out)["error_code"] == "invalid_request_file"


def test_shortlist_reports_an_unusable_inbox(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    request_path, _ = write_request(tmp_path)
    not_a_directory = tmp_path / "inbox"
    not_a_directory.write_text("x", encoding="utf-8")

    assert main(["shortlist", str(request_path), "--inbox", str(not_a_directory)]) == 2
    assert json.loads(capsys.readouterr().out)["error_code"] == "inbox_not_private"

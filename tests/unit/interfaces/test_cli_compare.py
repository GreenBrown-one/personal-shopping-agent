"""`compare` renders a Markdown comparison from saved search and detail pages."""

# ruff: noqa: RUF001 -- Chinese page and report text intentionally uses full-width punctuation.

import json
from decimal import Decimal
from pathlib import Path

import pytest

from personal_shopping_agent.domain import Budget, Money, ShoppingCriterion, ShoppingRequest
from personal_shopping_agent.infrastructure.settings import INBOX_DIR_ENV
from personal_shopping_agent.interfaces.cli import main
from personal_shopping_agent.sourcing.platforms import JDSearchAdapter
from personal_shopping_agent.sourcing.recall import build_recall_queries

FIXTURES = Path(__file__).parents[2] / "fixtures" / "jd"


def write_request(tmp_path: Path) -> tuple[Path, ShoppingRequest]:
    request = ShoppingRequest(
        query="24寸 2K 高刷 HDMI2.1 显示器",
        category="显示器",
        budget=Budget(
            maximum=Money(amount=Decimal("1000")), stretch_maximum=Money(amount=Decimal("1400"))
        ),
        criteria=(
            ShoppingCriterion(
                key="refresh_rate", hard_requirement=True, minimum=Decimal("201"), unit="Hz"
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


def save(inbox: Path, url: str, html: str, name: str) -> None:
    page = inbox / name
    page.write_text(f"<!-- saved from url=({len(url):04d}){url} -->\n{html}", encoding="utf-8")
    page.chmod(0o600)


def test_compare_reads_saved_detail_pages_and_skips_unparseable_ones(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    request_path, request = write_request(tmp_path)
    inbox = private_inbox(tmp_path)
    query = build_recall_queries(request)[0]
    save(
        inbox,
        JDSearchAdapter().build_search_url(query),
        (FIXTURES / "search_results_2026.html").read_text(encoding="utf-8"),
        "search.html",
    )
    detail = (FIXTURES / "product_detail_2026.html").read_text(encoding="utf-8")
    save(inbox, "https://item.jd.com/100356493626.html", detail, "good.html")
    save(inbox, "https://item.jd.com/100299962789.html", "<html>no title</html>", "bad.html")

    exit_code = main(
        ["compare", str(request_path), "--source-hdmi", "frl48", "--max-products", "3"],
        environment={INBOX_DIR_ENV: str(inbox)},
    )

    out = capsys.readouterr().out
    assert exit_code == 0
    assert out.startswith("# 商品对比：")
    assert "你的电脑 HDMI 能力：frl48" in out
    assert "300Hz（参数表）" in out
    assert "https://item.jd.com/100299962789.html" in out.split("## 未读取的详情页")[1]


def test_compare_without_search_pages_explains_next_step(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    request_path, _ = write_request(tmp_path)
    inbox = private_inbox(tmp_path)

    assert main(["compare", str(request_path), "--inbox", str(inbox)]) == 1
    assert json.loads(capsys.readouterr().out)["error_code"] == "no_search_pages"


@pytest.mark.parametrize(
    ("arguments", "code"),
    [
        (["--max-products", "0"], "invalid_max_products"),
        (["--inbox", "missing-inbox-file"], "inbox_not_private"),
    ],
)
def test_compare_rejects_bad_options(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], arguments: list[str], code: str
) -> None:
    request_path, _ = write_request(tmp_path)
    if "missing-inbox-file" in arguments:
        not_directory = tmp_path / "file-inbox"
        not_directory.write_text("x", encoding="utf-8")
        arguments = ["--inbox", str(not_directory)]

    assert main(["compare", str(request_path), *arguments]) == 2
    assert json.loads(capsys.readouterr().out)["error_code"] == code


def test_compare_rejects_an_invalid_request(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")

    assert main(["compare", str(bad)]) == 2
    assert json.loads(capsys.readouterr().out)["error_code"] == "invalid_request_file"

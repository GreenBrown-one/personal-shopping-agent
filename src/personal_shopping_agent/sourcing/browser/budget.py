"""Personal-scale limits for automatic collection: a daily page budget and a restriction cooldown.

The ledger is a small private JSON file. Every automatic page load is counted before it happens;
after the platform shows a verification, sign-in or rate-limit page, automatic collection pauses
for the cooldown and the user falls back to saving pages themselves.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from personal_shopping_agent.infrastructure.local_security import (
    LocalFileSecurityError,
    prepare_private_file,
)
from personal_shopping_agent.sourcing.browser.access import (
    PageAccessRestrictedError,
    StatusPage,
    StatusPageCollector,
)
from personal_shopping_agent.sourcing.browser.policy import NavigationPolicyError
from personal_shopping_agent.sourcing.discovery import PlatformAccessRestrictedError

DEFAULT_DAILY_PAGE_LIMIT = 60
DEFAULT_COOLDOWN = timedelta(hours=24)


class PageBudgetError(PlatformAccessRestrictedError):
    """Automatic collection is paused; saved-page (assisted) collection still works."""


@dataclass(frozen=True, slots=True)
class _State:
    day: str
    pages: int
    paused_until: datetime | None


class DailyPageBudget:
    """Count automatic page loads per local day and pause after a platform restriction."""

    def __init__(
        self,
        path: Path,
        *,
        daily_limit: int = DEFAULT_DAILY_PAGE_LIMIT,
        cooldown: timedelta = DEFAULT_COOLDOWN,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC).astimezone(),
    ) -> None:
        if not 1 <= daily_limit <= 500:
            raise ValueError("daily_limit must be between 1 and 500")
        self._path = path
        self._daily_limit = daily_limit
        self._cooldown = cooldown
        self._clock = clock

    def _load(self) -> _State:
        today = self._clock().date().isoformat()
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            paused = raw.get("paused_until")
            state = _State(
                day=str(raw["day"]),
                pages=int(raw["pages"]),
                paused_until=None if paused is None else datetime.fromisoformat(str(paused)),
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            state = _State(day=today, pages=0, paused_until=None)
        return state if state.day == today else _State(today, 0, state.paused_until)

    def _save(self, state: _State) -> None:
        try:
            prepare_private_file(self._path)
        except LocalFileSecurityError as error:
            raise PageBudgetError(
                "budget_file_not_private", "The collection budget file is not private."
            ) from error
        paused = None if state.paused_until is None else state.paused_until.isoformat()
        self._path.write_text(
            json.dumps({"day": state.day, "pages": state.pages, "paused_until": paused}),
            encoding="utf-8",
        )

    def remaining(self) -> int:
        """Pages still allowed today."""

        return max(self._daily_limit - self._load().pages, 0)

    def consume(self) -> None:
        """Count one page load or refuse it when paused or over the daily limit."""

        state = self._load()
        if state.paused_until is not None and self._clock() < state.paused_until:
            raise PageBudgetError(
                "automatic_collection_paused",
                "JD showed a verification or rate-limit page recently; automatic collection is "
                f"paused until {state.paused_until:%Y-%m-%d %H:%M}. Save pages yourself meanwhile.",
            )
        if state.pages >= self._daily_limit:
            raise PageBudgetError(
                "daily_page_budget_exhausted",
                f"Today's automatic collection limit of {self._daily_limit} pages is used up; "
                "continue tomorrow or save pages yourself.",
            )
        self._save(_State(state.day, state.pages + 1, None))

    def record_restriction(self) -> None:
        """Pause automatic collection for the cooldown after a platform restriction."""

        state = self._load()
        self._save(_State(state.day, state.pages, self._clock() + self._cooldown))


class BudgetedCollector:
    """Apply the daily budget to every automatic page load and pause on restrictions."""

    def __init__(self, collector: StatusPageCollector, budget: DailyPageBudget) -> None:
        self._collector = collector
        self._budget = budget

    async def open(self, url: str, *, screenshot: bool = False) -> StatusPage:
        self._budget.consume()
        try:
            return await self._collector.open(url, screenshot=screenshot)
        except PageAccessRestrictedError:
            self._budget.record_restriction()
            raise
        except NavigationPolicyError as error:
            if error.code == "sign_in_required":
                self._budget.record_restriction()
            raise

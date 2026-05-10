"""Guards — block new entries during FOMC/CPI windows and enforce daily caps."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

from .config import load_event_calendar


@dataclass
class GuardDecision:
    allowed: bool
    reason: str = ""


class EntryGuards:
    def __init__(self, config: dict):
        g = config.get("guards", {})
        self.one_per_day = g.get("one_entry_per_day", True)
        self.skip_fomc = g.get("skip_fomc_week", True)
        self.skip_cpi = g.get("skip_cpi_week", True)
        self.blackout_days_before = int(g.get("fomc_cpi_blackout_days", 2))

        cal = load_event_calendar()
        self._fomc = self._parse_dates(cal.get("fomc_2026", []))
        self._cpi = self._parse_dates(cal.get("cpi_2026", []))

    @staticmethod
    def _parse_dates(items) -> list[date]:
        out = []
        for d in items:
            if isinstance(d, date):
                out.append(d)
            else:
                out.append(date.fromisoformat(str(d)))
        return out

    def in_fomc_blackout(self, day: date) -> bool:
        if not self.skip_fomc:
            return False
        for ev in self._fomc:
            start = ev - timedelta(days=self.blackout_days_before)
            end = ev + timedelta(days=1)  # day-after still has IV crush volatility
            if start <= day <= end:
                return True
        return False

    def in_cpi_blackout(self, day: date) -> bool:
        if not self.skip_cpi:
            return False
        for ev in self._cpi:
            start = ev - timedelta(days=self.blackout_days_before)
            end = ev
            if start <= day <= end:
                return True
        return False

    def evaluate_entry(
        self,
        today: date,
        entries_today: int,
        market_is_open: bool,
        time_in_entry_window: bool,
    ) -> GuardDecision:
        if not market_is_open:
            return GuardDecision(False, "market closed")
        if not time_in_entry_window:
            return GuardDecision(False, "outside entry window (09:45-11:00 ET)")
        if self.one_per_day and entries_today >= 1:
            return GuardDecision(False, f"daily cap reached ({entries_today})")
        if self.in_fomc_blackout(today):
            return GuardDecision(False, "FOMC blackout")
        if self.in_cpi_blackout(today):
            return GuardDecision(False, "CPI blackout")
        return GuardDecision(True, "OK")

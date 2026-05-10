"""Scanner — finds the best CSP candidate across the universe.

The rule is: among SPY and QQQ, find the put expiring 5-10 days out
whose delta sits in [delta_min, delta_max], whose mid-price credit
meets min_credit, that passes liquidity checks, and whose collateral
fits the account budget. Pick the candidate with the highest
premium-to-collateral ratio.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

from .alpaca_client import AlpacaClient, OptionCandidate

log = logging.getLogger("scanner")


def _next_weekly_expirations(today: date, dte_min: int, dte_max: int) -> list[date]:
    """Returns expiration dates within the [dte_min, dte_max] window.

    SPY/QQQ have daily expirations Mon-Fri. We build the candidate list
    by walking from today + dte_min through today + dte_max and keeping
    weekdays only. The actual contract availability is verified at the
    chain fetch step.
    """
    out = []
    for offset in range(dte_min, dte_max + 1):
        d = today + timedelta(days=offset)
        if d.weekday() < 5:  # Mon-Fri
            out.append(d)
    return out


def _strike_window(spot: float, delta_max: float) -> tuple[float, float]:
    """Coarse strike window for delta target. We want OTM puts only.

    For a 7 DTE put, a 0.20 delta sits roughly 1-2% below spot.
    We widen to 5% below spot down to 0.5% below spot to be safe,
    then filter by actual delta.
    """
    high = spot * 0.995
    low = spot * 0.95
    return low, high


@dataclass
class ScanResult:
    candidate: Optional[OptionCandidate]
    rejection_reasons: list[str]


class Scanner:
    def __init__(self, alpaca: AlpacaClient, config: dict):
        self.alpaca = alpaca
        s = config["strategy"]
        a = config["account"]
        self.tickers = config["universe"]["tickers"]
        self.dte_min = s["dte_min"]
        self.dte_max = s["dte_max"]
        self.delta_min = s["delta_min"]
        self.delta_max = s["delta_max"]
        self.min_credit_per_share = s["min_credit"]
        self.min_oi = s["min_open_interest"]
        self.max_spread = s["max_bid_ask_spread"]
        self.max_collateral = a["max_collateral_per_position"]

    def scan(self, today: date) -> ScanResult:
        all_candidates: list[OptionCandidate] = []
        rejections: list[str] = []

        for ticker in self.tickers:
            try:
                spot = self.alpaca.get_underlying_price(ticker)
            except Exception as e:
                rejections.append(f"{ticker}: spot fetch failed: {e}")
                continue

            strike_low, strike_high = _strike_window(spot, self.delta_max)
            expirations = _next_weekly_expirations(today, self.dte_min, self.dte_max)
            log.info("Scanning %s spot=%.2f strikes=[%.2f, %.2f] expirations=%d",
                     ticker, spot, strike_low, strike_high, len(expirations))

            for exp in expirations:
                try:
                    chain = self.alpaca.get_put_chain(ticker, exp, strike_low, strike_high)
                except Exception as e:
                    rejections.append(f"{ticker} {exp}: chain fetch failed: {e}")
                    continue
                for c in chain:
                    reason = self._screen(c)
                    if reason is None:
                        all_candidates.append(c)
                    else:
                        rejections.append(f"{c.symbol}: {reason}")

        if not all_candidates:
            return ScanResult(None, rejections)

        # Rank by premium-to-collateral ratio
        all_candidates.sort(key=lambda c: c.premium_per_collateral_bps, reverse=True)
        winner = all_candidates[0]
        log.info(
            "Best candidate: %s strike=%.2f delta=%.2f mid=%.2f collateral=%.0f "
            "credit=%.0f ratio=%.1fbps",
            winner.symbol, winner.strike, winner.delta, winner.mid,
            winner.collateral, winner.credit, winner.premium_per_collateral_bps,
        )
        return ScanResult(winner, rejections)

    def _screen(self, c: OptionCandidate) -> Optional[str]:
        if c.delta < self.delta_min or c.delta > self.delta_max:
            return f"delta {c.delta:.3f} outside [{self.delta_min}, {self.delta_max}]"
        if c.mid < self.min_credit_per_share:
            return f"mid credit {c.mid:.2f} below min {self.min_credit_per_share:.2f}"
        if c.open_interest < self.min_oi:
            return f"OI {c.open_interest} below min {self.min_oi}"
        spread = c.ask - c.bid
        if spread > self.max_spread:
            return f"spread {spread:.2f} exceeds max {self.max_spread:.2f}"
        if c.collateral > self.max_collateral:
            return f"collateral {c.collateral:.0f} exceeds budget {self.max_collateral:.0f}"
        return None

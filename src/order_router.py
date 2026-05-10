"""Order router — places limit orders at mid-price with retry logic.

For options, market orders can fill at terrible prices. We always use
limit orders, start at mid, and walk the price toward the bid (when
selling) or toward the ask (when buying-to-close) on each retry.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Optional

from .alpaca_client import AlpacaClient
from .notifier import Notifier

log = logging.getLogger("order_router")


@dataclass
class FillResult:
    filled: bool
    avg_price: float = 0.0
    order_id: str = ""
    reason: str = ""


class OrderRouter:
    def __init__(self, alpaca: AlpacaClient, config: dict, notifier: Notifier):
        self.alpaca = alpaca
        self.notifier = notifier
        s = config["strategy"]
        self.max_attempts = s.get("max_order_attempts", 3)
        self.adjust = s.get("order_adjust_increment", 0.02)

    def sell_to_open(
        self, occ_symbol: str, target_price: float, qty: int = 1
    ) -> FillResult:
        """Submit a sell-to-open limit. Walk price down by `adjust` per retry."""
        return self._attempt(
            occ_symbol=occ_symbol,
            target_price=target_price,
            qty=qty,
            side="sell_to_open",
        )

    def buy_to_close(
        self, occ_symbol: str, target_price: float, qty: int = 1
    ) -> FillResult:
        """Submit a buy-to-close limit. Walk price up by `adjust` per retry."""
        return self._attempt(
            occ_symbol=occ_symbol,
            target_price=target_price,
            qty=qty,
            side="buy_to_close",
        )

    def _attempt(
        self, occ_symbol: str, target_price: float, qty: int, side: str
    ) -> FillResult:
        price = round(target_price, 2)
        last_order_id = ""
        for attempt in range(self.max_attempts):
            log.info(
                "%s %s qty=%d limit=%.2f attempt=%d/%d",
                side, occ_symbol, qty, price, attempt + 1, self.max_attempts,
            )
            try:
                if side == "sell_to_open":
                    order_id = self.alpaca.submit_sell_to_open_limit(
                        occ_symbol, price, qty
                    )
                else:
                    order_id = self.alpaca.submit_buy_to_close_limit(
                        occ_symbol, price, qty
                    )
                last_order_id = order_id
            except Exception as e:
                self.notifier.error(f"{side} submit failed: {e}")
                return FillResult(False, reason=f"submit error: {e}", order_id=last_order_id)

            # Wait briefly for fill, then check
            for _ in range(20):  # up to ~20 seconds
                time.sleep(1)
                try:
                    o = self.alpaca.get_order(order_id)
                except Exception:
                    continue
                status = str(getattr(o, "status", "")).lower()
                if "filled" in status:
                    avg = float(getattr(o, "filled_avg_price", 0) or 0)
                    return FillResult(True, avg_price=avg, order_id=order_id)
                if status in {"canceled", "rejected", "expired"}:
                    break

            # Cancel and walk price
            try:
                self.alpaca.cancel_order(order_id)
            except Exception:
                pass

            if side == "sell_to_open":
                price = round(max(price - self.adjust, 0.01), 2)
            else:
                price = round(price + self.adjust, 2)

        return FillResult(
            False,
            reason=f"no fill after {self.max_attempts} attempts",
            order_id=last_order_id,
        )

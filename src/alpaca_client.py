"""Alpaca API wrapper.

Wraps the alpaca-py SDK to provide a single clean surface for:
  - account state (cash, equity, positions)
  - option chain retrieval with Greeks
  - order placement (CSPs, CCs, closing orders)
  - position monitoring

Built against alpaca-py v0.30+. If the SDK signature shifts, fixes
should be localized to this file.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, date, timedelta
from typing import Optional

from alpaca.data.historical.option import OptionHistoricalDataClient
from alpaca.data.historical.stock import StockHistoricalDataClient
from alpaca.data.requests import (
    OptionChainRequest,
    OptionLatestQuoteRequest,
    StockLatestTradeRequest,
)
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import (
    AssetStatus,
    ContractType,
    OrderSide,
    OrderStatus,
    PositionIntent,
    QueryOrderStatus,
    TimeInForce,
)
from alpaca.trading.requests import (
    GetOptionContractsRequest,
    GetOrdersRequest,
    LimitOrderRequest,
    MarketOrderRequest,
)

from .config import Credentials

log = logging.getLogger("alpaca_client")


@dataclass
class OptionCandidate:
    """One leg of the option chain that has passed the screen."""
    symbol: str            # OCC symbol, e.g. "SPY260516P00570000"
    underlying: str        # SPY or QQQ
    expiration: date
    strike: float
    contract_type: str     # "put" or "call"
    bid: float
    ask: float
    mid: float
    delta: float
    open_interest: int
    underlying_price: float

    @property
    def collateral(self) -> float:
        return self.strike * 100  # Per contract collateral for a CSP

    @property
    def credit(self) -> float:
        # Credit collected if filled at mid (per contract)
        return self.mid * 100

    @property
    def premium_per_collateral_bps(self) -> float:
        # Credit / collateral in basis points — useful for ranking
        return (self.credit / self.collateral) * 10000 if self.collateral > 0 else 0


class AlpacaClient:
    def __init__(self, creds: Credentials):
        self.creds = creds
        self.trading = TradingClient(
            api_key=creds.api_key,
            secret_key=creds.api_secret,
            paper=creds.paper,
        )
        self.stock_data = StockHistoricalDataClient(
            api_key=creds.api_key,
            secret_key=creds.api_secret,
        )
        self.option_data = OptionHistoricalDataClient(
            api_key=creds.api_key,
            secret_key=creds.api_secret,
        )

    # ------------------------------------------------------------------
    # Account
    # ------------------------------------------------------------------
    def get_account(self):
        return self.trading.get_account()

    def cash_available(self) -> float:
        acct = self.get_account()
        return float(acct.cash)

    def buying_power(self) -> float:
        acct = self.get_account()
        return float(acct.buying_power)

    def list_positions(self):
        return self.trading.get_all_positions()

    def list_open_orders(self):
        req = GetOrdersRequest(status=QueryOrderStatus.OPEN)
        return self.trading.get_orders(filter=req)

    def market_clock(self):
        return self.trading.get_clock()

    # ------------------------------------------------------------------
    # Underlying price
    # ------------------------------------------------------------------
    def get_underlying_price(self, symbol: str) -> float:
        req = StockLatestTradeRequest(symbol_or_symbols=symbol)
        result = self.stock_data.get_stock_latest_trade(req)
        return float(result[symbol].price)

    # ------------------------------------------------------------------
    # Option chain
    # ------------------------------------------------------------------
    def get_put_chain(
        self,
        underlying: str,
        target_expiration: date,
        strike_low: float,
        strike_high: float,
    ) -> list[OptionCandidate]:
        """Returns put contracts in [strike_low, strike_high] expiring on target_expiration.
        Greeks and quotes attached.
        """
        return self._get_chain(
            underlying=underlying,
            expiration=target_expiration,
            strike_low=strike_low,
            strike_high=strike_high,
            contract_type="put",
        )

    def get_call_chain(
        self,
        underlying: str,
        target_expiration: date,
        strike_low: float,
        strike_high: float,
    ) -> list[OptionCandidate]:
        return self._get_chain(
            underlying=underlying,
            expiration=target_expiration,
            strike_low=strike_low,
            strike_high=strike_high,
            contract_type="call",
        )

    def _get_chain(
        self,
        underlying: str,
        expiration: date,
        strike_low: float,
        strike_high: float,
        contract_type: str,
    ) -> list[OptionCandidate]:
        """Fetches the option chain with greeks + quotes for the given filters.

        We use two calls:
          1. trading.get_option_contracts — gets contract metadata incl. open_interest
          2. data.get_option_chain — gets latest_quote and greeks (delta) per symbol
        """
        spot = self.get_underlying_price(underlying)
        ctype = ContractType.PUT if contract_type == "put" else ContractType.CALL

        # Contract metadata (open interest comes from here)
        contracts_req = GetOptionContractsRequest(
            underlying_symbols=[underlying],
            status=AssetStatus.ACTIVE,
            expiration_date=expiration,
            type=ctype,
            strike_price_gte=str(strike_low),
            strike_price_lte=str(strike_high),
            limit=200,
        )
        contracts_resp = self.trading.get_option_contracts(contracts_req)
        contracts = contracts_resp.option_contracts or []
        if not contracts:
            log.warning(
                "No %s contracts found for %s exp=%s strikes=[%s, %s]",
                contract_type, underlying, expiration, strike_low, strike_high,
            )
            return []

        # Snapshot for greeks + quotes — filtered to the same expiration/type/strike range
        snap_req = OptionChainRequest(
            underlying_symbol=underlying,
            type=ctype,
            expiration_date=expiration,
            strike_price_gte=strike_low,
            strike_price_lte=strike_high,
        )
        try:
            snapshots = self.option_data.get_option_chain(snap_req)
        except Exception as e:
            log.error("Option chain snapshot failed: %s", e)
            snapshots = {}

        # Sometimes snapshots is a dict-like, sometimes it has model attribute
        snap_map = snapshots if isinstance(snapshots, dict) else {}

        candidates: list[OptionCandidate] = []
        for c in contracts:
            snap = snap_map.get(c.symbol)
            if not snap:
                continue
            quote = getattr(snap, "latest_quote", None)
            greeks = getattr(snap, "greeks", None)
            if not quote or not greeks:
                continue

            bid = float(getattr(quote, "bid_price", 0) or 0)
            ask = float(getattr(quote, "ask_price", 0) or 0)
            if bid <= 0 or ask <= 0:
                continue
            mid = (bid + ask) / 2
            delta = abs(float(getattr(greeks, "delta", 0) or 0))
            oi = int(getattr(c, "open_interest", 0) or 0)

            candidates.append(OptionCandidate(
                symbol=c.symbol,
                underlying=underlying,
                expiration=c.expiration_date,
                strike=float(c.strike_price),
                contract_type=contract_type,
                bid=bid,
                ask=ask,
                mid=mid,
                delta=delta,
                open_interest=oi,
                underlying_price=spot,
            ))
        return candidates

    # ------------------------------------------------------------------
    # Latest single-contract quote (for monitoring open positions)
    # ------------------------------------------------------------------
    def get_option_quote(self, occ_symbol: str) -> Optional[tuple[float, float, float]]:
        """Returns (bid, ask, mid) or None if unavailable."""
        try:
            req = OptionLatestQuoteRequest(symbol_or_symbols=occ_symbol)
            resp = self.option_data.get_option_latest_quote(req)
            q = resp.get(occ_symbol)
            if not q:
                return None
            bid = float(q.bid_price or 0)
            ask = float(q.ask_price or 0)
            if bid <= 0 or ask <= 0:
                return None
            return bid, ask, (bid + ask) / 2
        except Exception as e:
            log.warning("get_option_quote failed for %s: %s", occ_symbol, e)
            return None

    # ------------------------------------------------------------------
    # Orders
    # ------------------------------------------------------------------
    def submit_sell_to_open_limit(
        self, occ_symbol: str, limit_price: float, qty: int = 1
    ) -> str:
        """Submits a sell-to-open limit order. Returns order id."""
        order = LimitOrderRequest(
            symbol=occ_symbol,
            qty=qty,
            side=OrderSide.SELL,
            time_in_force=TimeInForce.DAY,
            limit_price=round(limit_price, 2),
            position_intent=PositionIntent.SELL_TO_OPEN,
        )
        resp = self.trading.submit_order(order)
        return str(resp.id)

    def submit_buy_to_close_limit(
        self, occ_symbol: str, limit_price: float, qty: int = 1
    ) -> str:
        order = LimitOrderRequest(
            symbol=occ_symbol,
            qty=qty,
            side=OrderSide.BUY,
            time_in_force=TimeInForce.DAY,
            limit_price=round(limit_price, 2),
            position_intent=PositionIntent.BUY_TO_CLOSE,
        )
        resp = self.trading.submit_order(order)
        return str(resp.id)

    def cancel_order(self, order_id: str) -> None:
        self.trading.cancel_order_by_id(order_id)

    def get_order(self, order_id: str):
        return self.trading.get_order_by_id(order_id)

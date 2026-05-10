"""Position manager — monitors open positions and decides what to do.

For an open CSP:
  - close at $90 profit
  - hard stop at 2x credit loss
  - inside 1 DTE: if delta < 0.05, let expire; else evaluate roll-vs-assign
For an assigned position:
  - flip to CC mode, lock out new CSPs
  - sell weekly CC at strike >= cost basis if it pays >= cc_min_credit
  - if CC nothing meets bar, wait
For an open CC:
  - close at majority profit captured (mirrors CSP rule)
  - if expires ITM, shares get called away — flip back to CSP mode
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Optional

from .alpaca_client import AlpacaClient, OptionCandidate
from .journal import Journal
from .notifier import Notifier
from .order_router import OrderRouter
from .state import AgentState, AssignedShares, OpenCC, OpenCSP, StateStore

log = logging.getLogger("position_manager")


def _parse_occ_expiration(occ_symbol: str) -> date:
    """OCC: SYMBOL + YYMMDD + C/P + strike*1000 (8 digits)."""
    yymmdd = occ_symbol[-15:-9]
    return datetime.strptime(yymmdd, "%y%m%d").date()


class PositionManager:
    def __init__(
        self,
        alpaca: AlpacaClient,
        config: dict,
        notifier: Notifier,
        router: OrderRouter,
        journal: Journal,
        store: StateStore,
    ):
        self.alpaca = alpaca
        self.cfg = config
        self.notifier = notifier
        self.router = router
        self.journal = journal
        self.store = store

        s = config["strategy"]
        self.profit_take = s["profit_take_dollars"]
        self.expire_delta = s["expire_delta_threshold"]
        self.hard_stop_x = s["hard_stop_multiple"]
        self.defensive_dte = s["defensive_close_dte"]

        a = config["assignment"]
        self.cc_min_credit = a["cc_min_credit"]
        self.cc_dte = a["cc_dte_target"]
        self.cc_delta_max = a["cc_delta_max"]
        self.no_csp_when_assigned = a["no_new_csp_when_assigned"]

    # ------------------------------------------------------------------
    # Reconcile state with Alpaca account
    # ------------------------------------------------------------------
    def reconcile(self, state: AgentState) -> AgentState:
        """Cross-check our state with what Alpaca says we hold.

        - If we have an OpenCSP and the short put is no longer in account,
          assume it was closed/expired/assigned — we'll detect which.
        - If shares appear that we didn't open, treat them as assigned.
        """
        positions = self.alpaca.list_positions()
        held_options = {
            p.symbol: p for p in positions
            if getattr(p, "asset_class", "") == "us_option"
        }
        held_stock = {
            p.symbol: p for p in positions
            if getattr(p, "asset_class", "") == "us_equity"
        }

        # Detect assignment of an open CSP
        if state.open_csp and state.open_csp.occ_symbol not in held_options:
            shares = held_stock.get(state.open_csp.underlying)
            exp = date.fromisoformat(state.open_csp.expiration)
            if shares and int(getattr(shares, "qty", 0)) >= 100:
                self._record_assignment(state, shares)
            else:
                # Closed or expired worthless — log and clear
                self.notifier.info(
                    f"CSP {state.open_csp.occ_symbol} no longer in account "
                    f"and no underlying shares held. Treating as expired/closed."
                )
                self.journal.log_action(
                    action="CLEAR_CSP",
                    underlying=state.open_csp.underlying,
                    occ_symbol=state.open_csp.occ_symbol,
                    expiration=exp,
                    strike=state.open_csp.strike,
                    contract_type="put",
                    qty=state.open_csp.qty,
                    notes="reconcile: not in account, no shares — assumed closed",
                )
                state.open_csp = None
                state.mode = "cc" if state.assigned else "csp"

        # Detect CC closure / call-away
        if state.open_cc and state.open_cc.occ_symbol not in held_options:
            shares = held_stock.get(state.open_cc.underlying)
            if not shares or int(getattr(shares, "qty", 0)) < 100:
                self.notifier.info(
                    f"CC {state.open_cc.occ_symbol} closed and shares called away. "
                    f"Flipping back to CSP mode."
                )
                self.journal.log_action(
                    action="CALL_AWAY",
                    underlying=state.open_cc.underlying,
                    occ_symbol=state.open_cc.occ_symbol,
                    strike=state.open_cc.strike,
                    contract_type="call",
                    qty=state.open_cc.qty,
                )
                state.open_cc = None
                state.assigned = None
                state.mode = "csp"
            else:
                state.open_cc = None  # Closed but shares still here — back to wait mode

        self.store.save(state)
        return state

    def _record_assignment(self, state: AgentState, shares_position) -> None:
        underlying = state.open_csp.underlying
        cost = state.open_csp.strike  # Assigned at strike
        qty = int(getattr(shares_position, "qty", 100))
        self.notifier.warn(
            f"ASSIGNMENT detected: {underlying} {qty} shares at cost basis ${cost:.2f}"
        )
        self.journal.log_action(
            action="ASSIGN",
            underlying=underlying,
            occ_symbol=state.open_csp.occ_symbol,
            strike=state.open_csp.strike,
            contract_type="put",
            qty=state.open_csp.qty,
            underlying_price=cost,
            notes=f"shares={qty} cost_basis={cost}",
        )
        state.assigned = AssignedShares(
            underlying=underlying,
            qty=qty,
            cost_basis=cost,
            assigned_on=date.today().isoformat(),
        )
        state.open_csp = None
        state.mode = "cc"

    # ------------------------------------------------------------------
    # Manage open CSP (profit take, hard stop, expiry decision)
    # ------------------------------------------------------------------
    def manage_csp(self, state: AgentState) -> None:
        if not state.open_csp:
            return
        csp = state.open_csp
        quote = self.alpaca.get_option_quote(csp.occ_symbol)
        if not quote:
            self.notifier.warn(f"No quote for {csp.occ_symbol}; skipping management")
            return
        bid, ask, mid = quote

        # P&L: we sold for credit, current cost-to-close is mid * 100
        cost_to_close = mid * 100 * csp.qty
        original_credit = csp.credit_per_contract * csp.qty
        unrealized = original_credit - cost_to_close

        log.info(
            "CSP %s mid=%.2f cost_to_close=%.0f credit=%.0f unrealized=%.0f",
            csp.occ_symbol, mid, cost_to_close, original_credit, unrealized,
        )

        # 1) Profit take
        if unrealized >= self.profit_take * csp.qty:
            self.notifier.info(
                f"PROFIT TAKE: closing {csp.occ_symbol} at mid={mid:.2f}, "
                f"unrealized=${unrealized:.0f}"
            )
            fill = self.router.buy_to_close(csp.occ_symbol, mid, csp.qty)
            if fill.filled:
                realized = original_credit - (fill.avg_price * 100 * csp.qty)
                self.journal.log_action(
                    action="CLOSE_CSP",
                    underlying=csp.underlying,
                    occ_symbol=csp.occ_symbol,
                    strike=csp.strike,
                    contract_type="put",
                    qty=csp.qty,
                    credit=-fill.avg_price * 100 * csp.qty,
                    realized_pnl=realized,
                    notes=f"profit-take filled at {fill.avg_price:.2f}",
                )
                state.open_csp = None
                self.store.save(state)
            return

        # 2) Hard stop
        if cost_to_close >= self.hard_stop_x * original_credit:
            self.notifier.error(
                f"HARD STOP triggered on {csp.occ_symbol}: cost-to-close "
                f"${cost_to_close:.0f} >= {self.hard_stop_x}x credit ${original_credit:.0f}"
            )
            fill = self.router.buy_to_close(csp.occ_symbol, ask, csp.qty)  # cross spread
            if fill.filled:
                realized = original_credit - (fill.avg_price * 100 * csp.qty)
                self.journal.log_action(
                    action="STOP_CSP",
                    underlying=csp.underlying,
                    occ_symbol=csp.occ_symbol,
                    strike=csp.strike,
                    contract_type="put",
                    qty=csp.qty,
                    credit=-fill.avg_price * 100 * csp.qty,
                    realized_pnl=realized,
                    notes="hard stop",
                )
                state.open_csp = None
                self.store.save(state)
            return

        # 3) DTE-based decisions
        exp = date.fromisoformat(csp.expiration)
        dte = (exp - date.today()).days
        if dte <= self.defensive_dte:
            self._defensive_decision(state, csp, mid, ask)

    def _defensive_decision(self, state: AgentState, csp: OpenCSP, mid: float, ask: float) -> None:
        """At <= 1 DTE, decide: let expire, accept assignment, or close."""
        spot = self.alpaca.get_underlying_price(csp.underlying)

        # If spot is comfortably above strike and contract is cheap, let expire
        if spot >= csp.strike * 1.005 and mid < 0.15:
            self.notifier.info(
                f"EXPIRE-LIKELY: {csp.occ_symbol} strike={csp.strike:.2f} spot={spot:.2f} "
                f"mid={mid:.2f}; letting it expire"
            )
            return

        # If short strike is ITM, evaluate roll
        if spot < csp.strike:
            self.notifier.warn(
                f"ITM at {self.defensive_dte} DTE: {csp.occ_symbol} "
                f"strike={csp.strike:.2f} spot={spot:.2f}. Evaluating roll-vs-assignment."
            )
            roll_target = self._find_roll_candidate(csp, spot)
            original_remaining = csp.credit_per_contract * csp.qty - mid * 100 * csp.qty
            if roll_target:
                # Net credit if we roll: new credit - cost to close current
                cost_close = mid * 100 * csp.qty
                new_credit = roll_target.credit * csp.qty
                net = new_credit - cost_close
                if net > 0 and roll_target.strike <= csp.strike:
                    self.notifier.info(
                        f"ROLL: closing {csp.occ_symbol} (cost ${cost_close:.0f}), "
                        f"opening {roll_target.symbol} (credit ${new_credit:.0f}), "
                        f"net credit ${net:.0f}"
                    )
                    self._execute_roll(state, csp, mid, roll_target)
                    return
            self.notifier.warn(
                f"No profitable roll for {csp.occ_symbol}; accepting assignment per spec"
            )
            return

        # Otherwise just hold to expiration
        self.notifier.info(
            f"HOLD: {csp.occ_symbol} mid={mid:.2f} spot={spot:.2f} strike={csp.strike:.2f}"
        )

    def _find_roll_candidate(self, csp: OpenCSP, spot: float) -> Optional[OptionCandidate]:
        """Find a put 7 DTE further out, same-or-lower strike, paying credit."""
        target_exp = date.today() + timedelta(days=self.cfg["strategy"]["dte_target"])
        # Walk forward to find a weekday
        while target_exp.weekday() >= 5:
            target_exp += timedelta(days=1)
        chain = self.alpaca.get_put_chain(
            underlying=csp.underlying,
            target_expiration=target_exp,
            strike_low=spot * 0.95,
            strike_high=csp.strike,  # never roll up
        )
        if not chain:
            return None
        # Pick highest credit at delta <= 0.30
        eligible = [c for c in chain if c.delta <= 0.30 and c.mid >= 0.30]
        eligible.sort(key=lambda c: c.mid, reverse=True)
        return eligible[0] if eligible else None

    def _execute_roll(
        self, state: AgentState, csp: OpenCSP, close_price: float, new_leg: OptionCandidate
    ) -> None:
        # Close current
        close_fill = self.router.buy_to_close(csp.occ_symbol, close_price, csp.qty)
        if not close_fill.filled:
            self.notifier.error("Roll: close leg failed; aborting roll")
            return
        original_credit = csp.credit_per_contract * csp.qty
        realized = original_credit - (close_fill.avg_price * 100 * csp.qty)
        self.journal.log_action(
            action="CLOSE_CSP",
            underlying=csp.underlying,
            occ_symbol=csp.occ_symbol,
            strike=csp.strike,
            contract_type="put",
            qty=csp.qty,
            credit=-close_fill.avg_price * 100 * csp.qty,
            realized_pnl=realized,
            notes=f"roll-close filled at {close_fill.avg_price:.2f}",
        )
        # Open new
        open_fill = self.router.sell_to_open(new_leg.symbol, new_leg.mid, csp.qty)
        if not open_fill.filled:
            self.notifier.error("Roll: open leg failed; left flat")
            state.open_csp = None
            self.store.save(state)
            return
        self.journal.log_action(
            action="OPEN_CSP",
            underlying=new_leg.underlying,
            occ_symbol=new_leg.symbol,
            expiration=new_leg.expiration,
            strike=new_leg.strike,
            contract_type="put",
            qty=csp.qty,
            credit=open_fill.avg_price * 100 * csp.qty,
            delta=new_leg.delta,
            underlying_price=new_leg.underlying_price,
            notes="roll-open",
        )
        state.open_csp = OpenCSP(
            occ_symbol=new_leg.symbol,
            underlying=new_leg.underlying,
            strike=new_leg.strike,
            expiration=new_leg.expiration.isoformat(),
            qty=csp.qty,
            credit_per_contract=open_fill.avg_price * 100,
            opened_on=date.today().isoformat(),
        )
        self.store.save(state)

    # ------------------------------------------------------------------
    # Manage assigned shares — write CCs
    # ------------------------------------------------------------------
    def manage_assigned(self, state: AgentState) -> None:
        if not state.assigned or state.open_cc is not None:
            return
        a = state.assigned
        spot = self.alpaca.get_underlying_price(a.underlying)
        target_exp = date.today() + timedelta(days=self.cc_dte)
        while target_exp.weekday() >= 5:
            target_exp += timedelta(days=1)

        # Strikes >= cost basis only
        chain = self.alpaca.get_call_chain(
            underlying=a.underlying,
            target_expiration=target_exp,
            strike_low=a.cost_basis,
            strike_high=a.cost_basis * 1.10,
        )
        if not chain:
            self.notifier.info(
                f"Assigned {a.underlying} @ ${a.cost_basis:.2f}; no CC chain available today"
            )
            return

        eligible = [
            c for c in chain
            if c.strike >= a.cost_basis
            and c.mid >= self.cc_min_credit
            and c.delta <= self.cc_delta_max
        ]
        if not eligible:
            self.notifier.info(
                f"Assigned {a.underlying} @ ${a.cost_basis:.2f}; no CC strike at-or-above "
                f"cost pays >= ${self.cc_min_credit*100:.0f}. Waiting."
            )
            return

        # Pick highest premium that still meets all rules
        eligible.sort(key=lambda c: c.mid, reverse=True)
        winner = eligible[0]
        # Quantity = floor(shares / 100)
        contracts = max(a.qty // 100, 1)
        self.notifier.info(
            f"OPEN CC: {winner.symbol} strike={winner.strike:.2f} mid={winner.mid:.2f} "
            f"delta={winner.delta:.2f} qty={contracts}"
        )
        fill = self.router.sell_to_open(winner.symbol, winner.mid, contracts)
        if not fill.filled:
            self.notifier.warn(f"CC open did not fill: {fill.reason}")
            return
        self.journal.log_action(
            action="OPEN_CC",
            underlying=a.underlying,
            occ_symbol=winner.symbol,
            expiration=winner.expiration,
            strike=winner.strike,
            contract_type="call",
            qty=contracts,
            credit=fill.avg_price * 100 * contracts,
            delta=winner.delta,
            underlying_price=spot,
        )
        state.open_cc = OpenCC(
            occ_symbol=winner.symbol,
            underlying=a.underlying,
            strike=winner.strike,
            expiration=winner.expiration.isoformat(),
            qty=contracts,
            credit_per_contract=fill.avg_price * 100,
            opened_on=date.today().isoformat(),
        )
        self.store.save(state)

    def manage_cc(self, state: AgentState) -> None:
        if not state.open_cc:
            return
        cc = state.open_cc
        quote = self.alpaca.get_option_quote(cc.occ_symbol)
        if not quote:
            return
        bid, ask, mid = quote
        cost_to_close = mid * 100 * cc.qty
        original_credit = cc.credit_per_contract * cc.qty
        unrealized = original_credit - cost_to_close

        # Same profit-take rule as CSP
        if unrealized >= self.profit_take * cc.qty:
            fill = self.router.buy_to_close(cc.occ_symbol, mid, cc.qty)
            if fill.filled:
                realized = original_credit - (fill.avg_price * 100 * cc.qty)
                self.journal.log_action(
                    action="CLOSE_CC",
                    underlying=cc.underlying,
                    occ_symbol=cc.occ_symbol,
                    strike=cc.strike,
                    contract_type="call",
                    qty=cc.qty,
                    credit=-fill.avg_price * 100 * cc.qty,
                    realized_pnl=realized,
                    notes=f"CC profit-take at {fill.avg_price:.2f}",
                )
                state.open_cc = None
                self.store.save(state)

    # ------------------------------------------------------------------
    # Open a brand-new CSP
    # ------------------------------------------------------------------
    def open_csp(self, state: AgentState, candidate: OptionCandidate, qty: int = 1) -> bool:
        fill = self.router.sell_to_open(candidate.symbol, candidate.mid, qty)
        if not fill.filled:
            self.notifier.warn(
                f"CSP open did not fill for {candidate.symbol}: {fill.reason}"
            )
            return False
        self.notifier.info(
            f"OPENED CSP {candidate.symbol} strike={candidate.strike:.2f} "
            f"avg_fill={fill.avg_price:.2f} qty={qty}"
        )
        self.journal.log_action(
            action="OPEN_CSP",
            underlying=candidate.underlying,
            occ_symbol=candidate.symbol,
            expiration=candidate.expiration,
            strike=candidate.strike,
            contract_type="put",
            qty=qty,
            credit=fill.avg_price * 100 * qty,
            delta=candidate.delta,
            underlying_price=candidate.underlying_price,
        )
        state.open_csp = OpenCSP(
            occ_symbol=candidate.symbol,
            underlying=candidate.underlying,
            strike=candidate.strike,
            expiration=candidate.expiration.isoformat(),
            qty=qty,
            credit_per_contract=fill.avg_price * 100,
            opened_on=date.today().isoformat(),
        )
        self.store.save(state)
        return True

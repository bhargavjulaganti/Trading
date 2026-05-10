"""Entrypoint — wire everything together and run a single tick.

Usage:
  python -m src.main check           # connectivity + account snapshot
  python -m src.main scan            # one entry attempt + management pass
  python -m src.main monitor         # management pass only (no new entries)
  python -m src.main report          # show recent journal + weekly P&L
  python -m src.main loop            # continuous loop during market hours

Designed to be invoked from cron OR run as a daemon. State persists
in data/positions.json + data/journal.sqlite.
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import date, datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

from .alpaca_client import AlpacaClient
from .config import load_config, load_credentials
from .guards import EntryGuards
from .journal import Journal
from .notifier import Notifier
from .order_router import OrderRouter
from .position_manager import PositionManager
from .scanner import Scanner
from .state import StateStore


ET = ZoneInfo("America/New_York")


def _now_et() -> datetime:
    return datetime.now(ET)


def _in_window(now: datetime, start_str: str, end_str: str) -> bool:
    h1, m1 = (int(x) for x in start_str.split(":"))
    h2, m2 = (int(x) for x in end_str.split(":"))
    return dtime(h1, m1) <= now.time() <= dtime(h2, m2)


# ----------------------------------------------------------------------
# Wiring
# ----------------------------------------------------------------------
def build():
    creds = load_credentials()
    cfg = load_config()
    notifier = Notifier(cfg)
    alpaca = AlpacaClient(creds)
    journal = Journal(cfg["reporting"]["journal_db"])
    store = StateStore(cfg["reporting"]["positions_state"])
    router = OrderRouter(alpaca, cfg, notifier)
    scanner = Scanner(alpaca, cfg)
    guards = EntryGuards(cfg)
    pm = PositionManager(alpaca, cfg, notifier, router, journal, store)
    return cfg, notifier, alpaca, journal, store, scanner, guards, pm


# ----------------------------------------------------------------------
# Commands
# ----------------------------------------------------------------------
def cmd_check():
    cfg, n, alpaca, journal, store, *_ = build()
    n.info("=== CONNECTIVITY CHECK ===")
    try:
        acct = alpaca.get_account()
    except Exception as e:
        n.error(f"Cannot reach Alpaca: {e}")
        sys.exit(1)
    n.info(f"Account #: {acct.account_number}")
    n.info(f"Status: {acct.status}")
    n.info(f"Cash: ${float(acct.cash):,.2f}")
    n.info(f"Equity: ${float(acct.equity):,.2f}")
    n.info(f"Buying power: ${float(acct.buying_power):,.2f}")
    n.info(f"Options approved level: {getattr(acct, 'options_approved_level', 'n/a')}")
    n.info(f"Options trading level: {getattr(acct, 'options_trading_level', 'n/a')}")

    clock = alpaca.market_clock()
    n.info(f"Market is {'OPEN' if clock.is_open else 'CLOSED'}; "
           f"next open {clock.next_open}, next close {clock.next_close}")

    # Spot probe
    for sym in cfg["universe"]["tickers"]:
        try:
            spot = alpaca.get_underlying_price(sym)
            n.info(f"{sym} spot: ${spot:.2f}")
        except Exception as e:
            n.warn(f"Spot fetch failed for {sym}: {e}")

    state = store.load()
    n.info(f"State: mode={state.mode} csp={state.open_csp} cc={state.open_cc} "
           f"assigned={state.assigned}")
    n.info("=== CHECK COMPLETE ===")


def cmd_monitor():
    """Run a single management pass — no new entries."""
    cfg, n, alpaca, journal, store, scanner, guards, pm = build()
    state = store.load()
    state = pm.reconcile(state)
    if state.open_csp:
        pm.manage_csp(state)
    if state.assigned and not state.open_cc:
        pm.manage_assigned(state)
    if state.open_cc:
        pm.manage_cc(state)


def cmd_scan():
    """Management pass + entry attempt if conditions allow."""
    cfg, n, alpaca, journal, store, scanner, guards, pm = build()
    state = store.load()
    state = pm.reconcile(state)

    # Always run management first
    if state.open_csp:
        pm.manage_csp(state)
    if state.assigned and not state.open_cc:
        pm.manage_assigned(state)
    if state.open_cc:
        pm.manage_cc(state)

    # Reload — management may have closed positions
    state = store.load()

    # Entry rules
    if state.mode == "cc" or state.assigned:
        n.info("In CC mode (assigned); no new CSPs per spec.")
        return
    if state.open_csp:
        n.info(f"Already have an open CSP: {state.open_csp.occ_symbol}; skipping new entry.")
        return

    now = _now_et()
    today = now.date()
    clock = alpaca.market_clock()
    in_window = _in_window(now, cfg["strategy"]["entry_window_start"],
                            cfg["strategy"]["entry_window_end"])
    decision = guards.evaluate_entry(
        today=today,
        entries_today=journal.actions_today(),
        market_is_open=clock.is_open,
        time_in_entry_window=in_window,
    )
    if not decision.allowed:
        n.info(f"Entry blocked: {decision.reason}")
        return

    result = scanner.scan(today)
    if not result.candidate:
        n.info("No candidate passed screen today.")
        for r in result.rejection_reasons[:10]:
            n.info(f"  rejected: {r}")
        return

    cand = result.candidate
    # Capital check
    cash = alpaca.cash_available()
    buffer = cfg["account"]["cash_buffer"]
    if cand.collateral > cash - buffer:
        n.warn(
            f"Insufficient cash: need ${cand.collateral:.0f} + ${buffer} buffer, "
            f"have ${cash:.0f}. Skipping."
        )
        return

    pm.open_csp(state, cand, qty=1)


def cmd_report():
    cfg, n, alpaca, journal, store, *_ = build()
    today = date.today()
    week_start = today - timedelta(days=today.weekday())
    month_start = today.replace(day=1)
    week_pnl = journal.realized_pnl_between(week_start, today)
    month_pnl = journal.realized_pnl_between(month_start, today)
    target_w = cfg["reporting"]["weekly_target"]
    target_m_lo = cfg["reporting"]["monthly_target_low"]
    target_m_hi = cfg["reporting"]["monthly_target_high"]

    n.info("=== JOURNAL REPORT ===")
    n.info(f"Week-to-date P&L: ${week_pnl:.2f} / target ${target_w} "
           f"({week_pnl / target_w * 100:+.0f}%)")
    n.info(f"Month-to-date P&L: ${month_pnl:.2f} / target ${target_m_lo}-${target_m_hi}")
    n.info("--- Recent actions (last 10) ---")
    for r in journal.recent(10):
        n.info(
            f"  {r['ts']} {r['action']:10s} {r['underlying']:4s} {r['occ_symbol']} "
            f"strike={r['strike']} credit={r['credit']} pnl={r['realized_pnl']}"
        )
    state = store.load()
    n.info(f"--- State ---")
    n.info(f"  mode={state.mode}")
    n.info(f"  open_csp={state.open_csp}")
    n.info(f"  assigned={state.assigned}")
    n.info(f"  open_cc={state.open_cc}")


def cmd_loop():
    """Continuous mode — runs scan once at entry window, monitors every poll_interval."""
    cfg, n, alpaca, journal, store, scanner, guards, pm = build()
    poll = cfg["monitoring"]["poll_interval_seconds"]
    open_str = cfg["monitoring"]["market_open_et"]
    close_str = cfg["monitoring"]["market_close_et"]
    eod_str = cfg["monitoring"]["end_of_day_summary_et"]

    n.info(f"Loop started. Poll interval={poll}s. Market window {open_str}-{close_str} ET.")
    last_scan_day = None
    last_eod_day = None

    while True:
        try:
            now = _now_et()
            clock = alpaca.market_clock()
            today = now.date()

            if clock.is_open:
                # Entry attempt once per day during window
                if (last_scan_day != today
                        and _in_window(now, cfg["strategy"]["entry_window_start"],
                                        cfg["strategy"]["entry_window_end"])):
                    n.info("Running entry scan…")
                    cmd_scan()
                    last_scan_day = today

                # Continuous management
                cmd_monitor()

            # End of day report
            if (last_eod_day != today
                    and now.time() >= dtime(*(int(x) for x in eod_str.split(":")))):
                cmd_report()
                last_eod_day = today

        except Exception as e:
            n.error(f"Loop tick failed: {e}")

        time.sleep(poll)


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------
def main():
    p = argparse.ArgumentParser(description="CSP/CC paper-trading agent")
    p.add_argument("command", choices=["check", "scan", "monitor", "report", "loop"])
    args = p.parse_args()

    {
        "check": cmd_check,
        "scan": cmd_scan,
        "monitor": cmd_monitor,
        "report": cmd_report,
        "loop": cmd_loop,
    }[args.command]()


if __name__ == "__main__":
    main()

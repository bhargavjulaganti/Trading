# Project: CSP/CC Paper Trading Agent

This file is loaded automatically by Claude Code (and any Claude agent
working in this directory). It describes the project's intent, the
strategy rules that must not silently change, and the conventions for
extending the codebase.

## What this project is

An autonomous weekly cash-secured-put / covered-call agent for an
Alpaca **paper** account. The user runs this to validate whether a
disciplined premium-selling strategy can produce ~$500/week of realized
income on $100K of paper capital, before considering real money.

This is not a trading toy. The strategy rules below are load-bearing
and were chosen deliberately during a planning conversation with the
user. **Do not relax or invert any of these rules without an explicit
ask from the user, even if a change would seem to improve income.**

## Strategy rules — DO NOT silently change

1. **Universe is SPY or QQQ only.** Never expand to IWM, sector ETFs,
   single stocks, or anything else without an explicit ask.
2. **Cash-secured puts and covered calls only.** No spreads, no naked
   calls, no iron condors, no diagonals.
3. **Delta entry range is 0.15-0.20.** This is the assignment-avoidance
   choice. Don't widen it to chase income.
4. **7 DTE target.** Not 0DTE. The user explicitly rejected 0DTE for
   tail-risk reasons.
5. **Profit take at $90 realized per contract; hard stop at 2x credit
   loss.** The hard stop is mandatory. Do not remove or weaken it.
6. **Never sell a covered call below cost basis.** This is the user's
   firmest rule. If a CC at-or-above cost basis pays less than $30,
   the agent waits — it does not lower the strike.
7. **No new CSPs while assigned.** Once shares are assigned, the agent
   is in CC-only mode on that ticker until shares are called away.
8. **FOMC and CPI weeks are skipped for new entries.** The blackout
   includes the configured days before the event.
9. **One opening trade per day maximum.**
10. **Entry window is 09:45-11:00 ET only.** No after-hours, no
    pre-market, no late-day entries.

If a code change would alter any of these, surface it explicitly to
the user as a strategy change, not just a code change.

## Realistic income expectations

The user has been told and has accepted: realistic income on $100K
with this strategy is **$1,200-1,600/month average**, with $1,800-2,000
reachable only in elevated IV regimes (VIX > 18). When the user
reports a slow month, the answer is usually "this is normal," not
"the strategy is broken." Do not propose tightening parameters in
response to a normal slow month.

## Architecture

```
src/
  config.py          # Loads .env + config.yaml
  alpaca_client.py   # Single-surface wrapper over alpaca-py SDK
  scanner.py         # Picks best CSP candidate by premium-per-collateral
  guards.py          # FOMC/CPI blackout, daily entry cap, market hours
  order_router.py    # Limit orders at mid with retry-and-walk
  position_manager.py # Profit-take, hard stop, roll, assignment, CC mode
  state.py           # Persisted agent state (json)
  journal.py         # SQLite log of every action
  notifier.py        # Console + log file (Telegram-ready)
  main.py            # CLI: check / scan / monitor / report / loop
```

State of the world:
- `data/positions.json` — what the agent thinks it holds (mode, CSP, CC, assigned shares)
- `data/journal.sqlite` — every action ever taken, with realized P&L
- Alpaca account is the source of truth; `position_manager.reconcile()` cross-checks each pass

## Conventions

- All tunable parameters live in `config.yaml`. New parameters go there
  too — never hardcode strategy values in the Python.
- Errors during a single tick are logged and the loop continues; we do
  not crash on a transient API error.
- Every action that changes account state must also call `journal.log_action()`.
- New OCC symbols, expiration dates, and Greeks always come from the
  Alpaca SDK — do not parse OCC strings except for the documented
  expiration helper.

## How to test changes locally

```bash
# Smoke test (no API calls):
python3 -c "from src.scanner import Scanner; print('imports OK')"

# Full check (live API):
python -m src.main check

# Single management pass without entering:
python -m src.main monitor

# Replay journal:
python -m src.main report
```

There is no automated test suite yet. Before landing a non-trivial
change, run `check` + `monitor` against the paper account and confirm
no errors and no unintended state changes.

## What requires user confirmation before changing

- Any value in `config.yaml` under `strategy:` or `assignment:`
- Any value in `calendar/fomc_cpi.yaml`
- The hard stop multiple
- The profit-take threshold
- The delta entry range
- Adding or removing a ticker from the universe
- The "no CC below cost basis" rule
- Anything that places real-money orders (set `paper: true` in `.env`)

## What can be changed without asking

- Logging detail and format
- Notifier wiring (e.g. adding Telegram, Discord, email)
- Internal refactors that preserve behavior
- New journal columns / report metrics
- Documentation updates
- Test additions

## Future work the user has mentioned

- Telegram notifications (token + chat ID will be added to config later)
- Backtest mode against historical Alpaca data
- Possibly migrating to real money if paper validation holds across
  at least one volatility regime

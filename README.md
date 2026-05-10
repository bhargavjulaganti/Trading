# CSP/CC Paper Trading Agent

Autonomous weekly cash-secured-put / covered-call agent for an Alpaca
paper account. Targets $500/week of realized premium income on a
$100K paper balance, trading SPY or QQQ only.

## Strategy summary

- **Universe**: SPY or QQQ (one position at a time)
- **Entry**: 7 DTE put, 0.15–0.20 delta, mid credit ≥ $1.10/share ($110+/contract)
- **Profit take**: close when realized profit ≥ $90 per contract
- **Hard stop**: 2× credit loss
- **Defensive close**: at 1 DTE — let expire if delta < 0.05, else evaluate roll
- **Roll rule**: same-or-lower strike only, must be net credit
- **Assignment branch**: when assigned, lock to CC mode on that ticker.
  Only sell calls at strikes ≥ cost basis paying ≥ $30 credit.
  No new CSPs while assigned.
- **Guards**: skip new entries during FOMC week, CPI week, weekends,
  outside the 09:45–11:00 ET entry window. One opening trade per day max.

All parameters live in `config.yaml` — tune without touching code.

## Setup

```bash
cd ~/Documents/Claude/Projects/Trading
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

The `.env` file is already populated with your paper API credentials.

## Commands

```bash
python -m src.main check     # Connectivity + account snapshot
python -m src.main scan      # Single management + entry attempt
python -m src.main monitor   # Management pass only (no new entries)
python -m src.main report    # Recent journal + week/month P&L
python -m src.main loop      # Continuous loop during market hours
```

### Recommended cron schedule (alternative to `loop`)

```cron
# Entry attempt — once between 09:45 and 11:00 ET, weekdays
50 9 * * 1-5    cd ~/Documents/Claude/Projects/Trading && .venv/bin/python -m src.main scan

# Management — every 15 min during market hours
*/15 10-16 * * 1-5  cd ~/Documents/Claude/Projects/Trading && .venv/bin/python -m src.main monitor

# End-of-day report
20 16 * * 1-5    cd ~/Documents/Claude/Projects/Trading && .venv/bin/python -m src.main report
```

### Recommended first run

```bash
# 1. Verify everything connects
python -m src.main check

# 2. Once during market hours, run a single scan
python -m src.main scan

# 3. Look at the report
python -m src.main report

# 4. When you're confident, switch to the loop
python -m src.main loop
```

## Project layout

```
Trading/
  config.yaml                 # All strategy parameters
  calendar/fomc_cpi.yaml      # FOMC + CPI release dates
  src/
    config.py                 # Loads .env + config.yaml
    alpaca_client.py          # Wrapper over alpaca-py SDK
    scanner.py                # Finds best CSP candidate
    guards.py                 # FOMC/CPI blackout + daily cap
    order_router.py           # Limit orders with retry/walk
    position_manager.py       # Profit-take, stops, roll, assignment, CC
    state.py                  # Persisted agent state (json)
    journal.py                # SQLite trade log
    notifier.py               # Console + file logging (Telegram-ready)
    main.py                   # CLI entrypoint
  data/
    journal.sqlite            # Every trade action
    positions.json            # Current state
  logs/agent.log              # Append-only log
```

## What gets logged

`data/journal.sqlite` records every action with timestamp, OCC symbol,
strike, credit, delta, and realized P&L (when applicable). `report`
queries this for week-to-date and month-to-date numbers.

`logs/agent.log` is the append-only console log.

## Adding Telegram later

1. Message `@BotFather` on Telegram, run `/newbot`, save the token.
2. Send your new bot any message, then visit
   `https://api.telegram.org/bot<TOKEN>/getUpdates` to get the chat ID.
3. In `config.yaml`, set:
   ```yaml
   notifications:
     telegram_enabled: true
     telegram_bot_token: "<token>"
     telegram_chat_id: "<id>"
   ```

No code changes needed.

## Safety notes

- Agent submits live orders to the **paper** account only (set in `.env`).
- To sanity-check before real-money use, treat the first month of paper
  data as informational only — not validation. A vol spike (VIX > 25)
  during the test window is worth more than three quiet months.
- Hard stops are mandatory and configured at 2× credit. Don't disable.

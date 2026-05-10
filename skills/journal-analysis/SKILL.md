---
name: journal-analysis
description: Use this skill when the user wants to analyze trade history, review performance, debug what the agent did or didn't do, or understand week-over-week or month-over-month results. Trigger on questions like "how did last week go," "why didn't we trade Tuesday," "show me the assignments this month," "what's the win rate," or anything that requires querying `data/journal.sqlite`. Do NOT trigger for live position questions — those should query Alpaca directly via `python -m src.main check`.
---

# Journal Analysis

The agent writes every action to `data/journal.sqlite`. This skill
contains the queries and analysis patterns for understanding the
agent's behavior and performance.

## Schema reminder

```sql
CREATE TABLE trades (
    id INTEGER PRIMARY KEY,
    ts TEXT,                    -- ISO timestamp
    action TEXT,                -- OPEN_CSP, CLOSE_CSP, EXPIRE_CSP, ASSIGN,
                                -- OPEN_CC, CLOSE_CC, EXPIRE_CC, ROLL,
                                -- STOP_CSP, CALL_AWAY, CLEAR_CSP, CONFIG_CHANGE
    underlying TEXT,
    occ_symbol TEXT,
    expiration TEXT,
    strike REAL,
    contract_type TEXT,
    qty INTEGER,
    credit REAL,                -- Positive = received, negative = paid
    fees REAL,
    delta REAL,
    underlying_price REAL,
    realized_pnl REAL,          -- Only set on closes/expires
    notes TEXT
);
```

## Common queries

### Weekly P&L
```sql
SELECT date(ts) AS day, SUM(realized_pnl) AS pnl
FROM trades
WHERE date(ts) >= date('now', '-7 days')
  AND realized_pnl IS NOT NULL
GROUP BY day
ORDER BY day;
```

### Win rate
```sql
SELECT
  SUM(CASE WHEN realized_pnl > 0 THEN 1 ELSE 0 END) * 1.0 / COUNT(*) AS win_rate,
  COUNT(*) AS total_trades,
  AVG(realized_pnl) AS avg_pnl,
  AVG(CASE WHEN realized_pnl > 0 THEN realized_pnl END) AS avg_win,
  AVG(CASE WHEN realized_pnl < 0 THEN realized_pnl END) AS avg_loss
FROM trades
WHERE realized_pnl IS NOT NULL;
```

### Assignments
```sql
SELECT date(ts) AS day, underlying, strike, notes
FROM trades
WHERE action = 'ASSIGN'
ORDER BY ts DESC;
```

### Why didn't we trade on day X
1. Check if X is a FOMC/CPI blackout — see `calendar/fomc_cpi.yaml`.
2. Check if a position was already open that day:
   ```sql
   SELECT * FROM trades WHERE date(ts) = 'YYYY-MM-DD';
   ```
3. Check `logs/agent.log` around that date for "Entry blocked" lines —
   the guard tells you why in plain English.

### Per-ticker performance
```sql
SELECT underlying,
       COUNT(*) AS trades,
       SUM(realized_pnl) AS total_pnl,
       AVG(realized_pnl) AS avg_pnl
FROM trades
WHERE realized_pnl IS NOT NULL
GROUP BY underlying;
```

## Sanity checks before drawing conclusions

- **Sample size matters.** Don't conclude the strategy is broken from
  10 trades. The realistic monthly trade count is 8-15.
- **Vol regime matters more than month boundaries.** Compare months by
  average VIX, not just calendar.
- **Assignment isn't always bad.** A single assignment + successful
  CC cycle can still be net-positive vs. closing the put for a loss.
- **Slow months are normal.** $1,200-1,600 average is the expected
  range, not the floor.

## When to recommend a parameter change

Only after at least:
- 30 days of trade data, AND
- 15 closed trades, AND
- An identified pattern that contradicts the strategy's intent (e.g.
  consistent assignment despite 0.15 delta entries — which would
  suggest the delta source is unreliable or markets have regimed).

Don't tune off two bad weeks.

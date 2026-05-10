---
name: strategy-tuning
description: Use this skill whenever the user wants to change strategy parameters in this trading agent — delta ranges, DTE windows, profit-take thresholds, hard stops, credit minimums, the assignment-avoidance rule, or anything in config.yaml under `strategy:` or `assignment:`. Trigger on phrases like "tune the strategy," "change the delta," "raise the credit target," "tighten the stop," or any tweak that affects how trades are entered or managed. Do NOT trigger for adding notifications, refactoring code, or changing the ticker universe (that's a separate decision the user has framed as fixed).
---

# Strategy Tuning

The user has thought carefully about the strategy rules. Most parameter
changes have non-obvious second-order effects on assignment risk and
income variance. Before changing any strategy parameter:

## Step 1 — Identify what's actually being asked

Common requests and what they really mean:

- *"It's making too little money"* → User wants higher delta or shorter
  DTE. Do NOT just bump delta. Explain the assignment-risk trade-off
  with numbers. Often the answer is "income is in the realistic range,
  this is normal" — not a parameter change.
- *"It's getting assigned too often"* → User wants lower delta or wider
  DTE. Verify by checking `data/journal.sqlite` for actual assignment
  count vs trade count before changing anything.
- *"Close earlier / later"* → Adjust `profit_take_dollars`. Lower
  values = higher win rate, lower per-trade income. Higher values =
  more held-to-expiry, more pin risk.
- *"Stop loss feels wrong"* → Adjust `hard_stop_multiple`. Never set
  below 1.5. Never remove the stop.

## Step 2 — Run a sanity check before editing config.yaml

For any proposed change, compute and surface:

1. The trade count this would have changed in the last 30 days
   (query `data/journal.sqlite`).
2. The realistic income range under the new parameter (use the same
   math we used at planning time — credit per trade × trades per
   month × profit-take fraction).
3. Whether the change crosses any "DO NOT silently change" rule in
   `CLAUDE.md`. If it does, surface that explicitly and require the
   user's confirmation.

## Step 3 — Edit config.yaml only

Strategy parameters live in `config.yaml`. Never hardcode them into
Python files. If a new parameter is needed, add it to `config.yaml`
and read it in the relevant module.

## Step 4 — Update the journal note

When committing a strategy change, add a row to `data/journal.sqlite`
manually noting the change, the date, and the reason. This lets the
user trace which parameter set produced which outcomes.

```sql
INSERT INTO trades (ts, action, underlying, occ_symbol, notes)
VALUES (datetime('now'), 'CONFIG_CHANGE', 'N/A', 'N/A',
        'changed delta_max from 0.20 to 0.22 — user wants slightly more income');
```

## Hard guardrails — these are non-negotiable

- `delta_max` must not exceed 0.30 (above that we're in clear
  assignment territory and the strategy character changes).
- `hard_stop_multiple` must not drop below 1.5.
- `min_credit` must not drop below 0.50 per share (junk premium).
- `dte_min` must not drop below 5 (we explicitly rejected 0DTE).
- The `no_new_csp_when_assigned` rule must stay true.
- The CC-strike-must-be-above-cost rule must stay true.

If the user asks to change any of the above, push back and confirm
they understand the strategy character is shifting.

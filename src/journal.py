"""SQLite journal for every action the agent takes.

This is the source of truth for performance review. Every order,
fill, close, expiry, assignment, and CC cycle gets logged here.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, date
from pathlib import Path
from typing import Iterator, Optional

from .config import PROJECT_ROOT


SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,                     -- ISO timestamp
    action TEXT NOT NULL,                 -- OPEN_CSP, CLOSE_CSP, EXPIRE_CSP, ASSIGN, OPEN_CC, CLOSE_CC, EXPIRE_CC, ROLL
    underlying TEXT NOT NULL,
    occ_symbol TEXT NOT NULL,
    expiration TEXT,
    strike REAL,
    contract_type TEXT,
    qty INTEGER,
    credit REAL,                          -- positive when receiving, negative when paying
    fees REAL DEFAULT 0,
    delta REAL,
    underlying_price REAL,
    realized_pnl REAL,                    -- realized P&L from this action (close/expire only)
    notes TEXT
);

CREATE INDEX IF NOT EXISTS idx_trades_ts ON trades(ts);
CREATE INDEX IF NOT EXISTS idx_trades_action ON trades(action);

CREATE TABLE IF NOT EXISTS daily_summary (
    day TEXT PRIMARY KEY,                 -- YYYY-MM-DD
    realized_pnl REAL DEFAULT 0,
    open_count INTEGER DEFAULT 0,
    close_count INTEGER DEFAULT 0,
    notes TEXT
);
"""


class Journal:
    def __init__(self, db_path: str):
        self.path = PROJECT_ROOT / db_path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------
    def log_action(
        self,
        action: str,
        underlying: str,
        occ_symbol: str,
        expiration: Optional[date] = None,
        strike: Optional[float] = None,
        contract_type: Optional[str] = None,
        qty: int = 1,
        credit: float = 0.0,
        fees: float = 0.0,
        delta: Optional[float] = None,
        underlying_price: Optional[float] = None,
        realized_pnl: Optional[float] = None,
        notes: Optional[str] = None,
    ) -> int:
        with self._conn() as c:
            cur = c.execute(
                """INSERT INTO trades
                   (ts, action, underlying, occ_symbol, expiration, strike,
                    contract_type, qty, credit, fees, delta, underlying_price,
                    realized_pnl, notes)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    datetime.utcnow().isoformat(timespec="seconds"),
                    action,
                    underlying,
                    occ_symbol,
                    expiration.isoformat() if expiration else None,
                    strike,
                    contract_type,
                    qty,
                    credit,
                    fees,
                    delta,
                    underlying_price,
                    realized_pnl,
                    notes,
                ),
            )
            return cur.lastrowid

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------
    def realized_pnl_between(self, start: date, end: date) -> float:
        with self._conn() as c:
            row = c.execute(
                """SELECT COALESCE(SUM(realized_pnl), 0) AS total
                   FROM trades
                   WHERE realized_pnl IS NOT NULL
                     AND date(ts) BETWEEN ? AND ?""",
                (start.isoformat(), end.isoformat()),
            ).fetchone()
            return float(row["total"] or 0)

    def recent(self, n: int = 20) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT * FROM trades ORDER BY id DESC LIMIT ?", (n,)
            ).fetchall()
            return [dict(r) for r in rows]

    def actions_today(self) -> int:
        today = date.today().isoformat()
        with self._conn() as c:
            row = c.execute(
                """SELECT COUNT(*) AS n FROM trades
                   WHERE date(ts) = ? AND action IN ('OPEN_CSP', 'OPEN_CC')""",
                (today,),
            ).fetchone()
            return int(row["n"] or 0)

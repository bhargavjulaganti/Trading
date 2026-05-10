"""Persisted state — what positions the agent thinks it owns.

The Alpaca account is the source of truth, but we keep a parallel
state file so we can carry context across runs (e.g. cost basis per
share when assigned, original credit when CSP was opened).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, asdict, field
from datetime import date
from pathlib import Path
from typing import Optional

from .config import PROJECT_ROOT


@dataclass
class OpenCSP:
    occ_symbol: str
    underlying: str
    strike: float
    expiration: str        # ISO
    qty: int
    credit_per_contract: float  # Original credit collected (dollars)
    opened_on: str         # ISO date

    @property
    def collateral(self) -> float:
        return self.strike * 100 * self.qty


@dataclass
class AssignedShares:
    underlying: str
    qty: int
    cost_basis: float       # Per share (= strike of the assigned put)
    assigned_on: str        # ISO date


@dataclass
class OpenCC:
    occ_symbol: str
    underlying: str
    strike: float
    expiration: str
    qty: int
    credit_per_contract: float
    opened_on: str


@dataclass
class AgentState:
    mode: str = "csp"       # "csp" or "cc"
    open_csp: Optional[OpenCSP] = None
    assigned: Optional[AssignedShares] = None
    open_cc: Optional[OpenCC] = None

    def to_dict(self) -> dict:
        return {
            "mode": self.mode,
            "open_csp": asdict(self.open_csp) if self.open_csp else None,
            "assigned": asdict(self.assigned) if self.assigned else None,
            "open_cc": asdict(self.open_cc) if self.open_cc else None,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "AgentState":
        s = cls()
        s.mode = d.get("mode", "csp")
        if d.get("open_csp"):
            s.open_csp = OpenCSP(**d["open_csp"])
        if d.get("assigned"):
            s.assigned = AssignedShares(**d["assigned"])
        if d.get("open_cc"):
            s.open_cc = OpenCC(**d["open_cc"])
        return s


class StateStore:
    def __init__(self, path: str):
        self.path = PROJECT_ROOT / path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def load(self) -> AgentState:
        if not self.path.exists():
            return AgentState()
        with open(self.path) as f:
            return AgentState.from_dict(json.load(f))

    def save(self, state: AgentState) -> None:
        with open(self.path, "w") as f:
            json.dump(state.to_dict(), f, indent=2)

"""Loads strategy configuration and credentials."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Credentials:
    api_key: str
    api_secret: str
    paper: bool
    base_url: str


def load_credentials() -> Credentials:
    """Loads Alpaca credentials from .env in the project root."""
    load_dotenv(PROJECT_ROOT / ".env")
    api_key = os.getenv("ALPACA_API_KEY")
    api_secret = os.getenv("ALPACA_API_SECRET")
    if not api_key or not api_secret:
        raise RuntimeError(
            "Missing ALPACA_API_KEY or ALPACA_API_SECRET in .env. "
            "Generate them at app.alpaca.markets (Paper Trading -> API Keys)."
        )
    return Credentials(
        api_key=api_key,
        api_secret=api_secret,
        paper=os.getenv("ALPACA_PAPER", "true").lower() == "true",
        base_url=os.getenv("ALPACA_BASE_URL", "https://paper-api.alpaca.markets"),
    )


def load_config() -> dict[str, Any]:
    """Loads strategy config from config.yaml."""
    with open(PROJECT_ROOT / "config.yaml") as f:
        return yaml.safe_load(f)


def load_event_calendar() -> dict[str, list[str]]:
    """Loads FOMC/CPI blackout dates."""
    with open(PROJECT_ROOT / "calendar" / "fomc_cpi.yaml") as f:
        return yaml.safe_load(f)

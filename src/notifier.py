"""Notifier — outputs status messages to console + log file.

Telegram is a no-op for now; the wiring is here so we can fill in
the bot token + chat id later without changing call sites.
"""
from __future__ import annotations

import logging
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

import requests

from .config import PROJECT_ROOT


_LOGGER_CONFIGURED = False


def _ensure_logger(log_file: Optional[str]) -> logging.Logger:
    global _LOGGER_CONFIGURED
    logger = logging.getLogger("trading_agent")
    if _LOGGER_CONFIGURED:
        return logger

    logger.setLevel(logging.INFO)
    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )

    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(sh)

    if log_file:
        path = (PROJECT_ROOT / log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(path)
        fh.setFormatter(fmt)
        logger.addHandler(fh)

    _LOGGER_CONFIGURED = True
    return logger


class Notifier:
    def __init__(self, config: dict):
        n = config.get("notifications", {})
        r = config.get("reporting", {})
        self.console = n.get("console", True)
        self.log_file = r.get("log_file", "logs/agent.log") if n.get("log_file", True) else None
        self.telegram_enabled = n.get("telegram_enabled", False)
        self.telegram_token = n.get("telegram_bot_token", "")
        self.telegram_chat_id = n.get("telegram_chat_id", "")
        self._logger = _ensure_logger(self.log_file)

    def info(self, message: str) -> None:
        self._logger.info(message)
        if self.telegram_enabled:
            self._send_telegram(message)

    def warn(self, message: str) -> None:
        self._logger.warning(message)
        if self.telegram_enabled:
            self._send_telegram(f"WARN: {message}")

    def error(self, message: str) -> None:
        self._logger.error(message)
        if self.telegram_enabled:
            self._send_telegram(f"ERROR: {message}")

    def trade(self, action: str, **fields) -> None:
        """Specialized trade event — formatted consistently."""
        bits = [f"{k}={v}" for k, v in fields.items()]
        msg = f"TRADE {action} | " + " ".join(bits)
        self.info(msg)

    def _send_telegram(self, text: str) -> None:
        if not (self.telegram_token and self.telegram_chat_id):
            return
        try:
            requests.post(
                f"https://api.telegram.org/bot{self.telegram_token}/sendMessage",
                json={"chat_id": self.telegram_chat_id, "text": text},
                timeout=5,
            )
        except Exception as e:
            self._logger.warning("Telegram send failed: %s", e)

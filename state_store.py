"""Lightweight JSON state persistence shared between main.py and app.py."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any, Dict

MAX_ALERT_HISTORY = 50


def _default_state() -> Dict[str, Any]:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return {
        "last_alerted_candle_time": None,
        "api_calls_date": today,
        "api_calls_today": 0,
        "api_status": {
            "connected": None,
            "message": "Not checked yet",
            "last_checked_utc": None,
        },
        "latest_snapshot": None,
        "alert_history": [],
        "mt5_trade_state": {},
    }


def load_state(state_file: str) -> Dict[str, Any]:
    """Load persisted state, resetting daily API counter on a new UTC day."""
    path = Path(state_file)
    if not path.exists():
        return _default_state()

    try:
        with path.open("r", encoding="utf-8") as fh:
            state = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return _default_state()

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if state.get("api_calls_date") != today:
        state["api_calls_date"] = today
        state["api_calls_today"] = 0

    state.setdefault("last_alerted_candle_time", None)
    state.setdefault("api_status", {"connected": None, "message": "Unknown", "last_checked_utc": None})
    state.setdefault("latest_snapshot", None)
    state.setdefault("alert_history", [])
    state.setdefault("mt5_trade_state", {})
    return state


def save_state(state_file: str, state: Dict[str, Any]) -> None:
    """Atomically write state JSON to disk so readers never see partial writes."""
    path = Path(state_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".tmp")
    with tmp_path.open("w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)
    os.replace(tmp_path, path)


def record_api_call(
    state: Dict[str, Any],
    connected: bool,
    message: str,
    increment_counter: bool = True,
) -> None:
    """Update connection status and optionally increment Twelve Data's daily call counter."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if state.get("api_calls_date") != today:
        state["api_calls_date"] = today
        state["api_calls_today"] = 0

    if increment_counter:
        state["api_calls_today"] = int(state.get("api_calls_today", 0)) + 1
    state["api_status"] = {
        "connected": connected,
        "message": message,
        "last_checked_utc": datetime.now(timezone.utc).isoformat(),
    }


def append_alert(state: Dict[str, Any], entry: Dict[str, Any]) -> None:
    """Prepend an alert entry and keep at most MAX_ALERT_HISTORY items."""
    history = state.get("alert_history", [])
    history.insert(0, entry)
    state["alert_history"] = history[:MAX_ALERT_HISTORY]

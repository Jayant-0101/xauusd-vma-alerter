"""Twelve Data REST API client for fetching closed OHLCV candlesticks."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Optional

import pandas as pd
import requests

TWELVEDATA_TIME_SERIES_URL = "https://api.twelvedata.com/time_series"


def _parse_interval_minutes(interval: str) -> int:
    """Convert Twelve Data interval strings like '15min' or '1h' into minutes."""
    match = re.fullmatch(r"(\d+)\s*(min|h|day|week)", interval.strip().lower())
    if not match:
        raise ValueError(f"Unsupported interval format: {interval!r}")
    value = int(match.group(1))
    unit = match.group(2)
    if unit == "min":
        return value
    if unit == "h":
        return value * 60
    if unit == "day":
        return value * 1440
    return value * 10080


def fetch_closed_candles(
    api_key: str,
    symbol: str = "XAU/USD",
    interval: str = "15min",
    outputsize: int = 100,
    timeout: int = 15,
    now_utc: Optional[datetime] = None,
) -> pd.DataFrame:
    """Fetch time-series candles from Twelve Data and drop any unclosed bar.

    Returns a DataFrame sorted oldest-to-newest with columns:
    ['datetime', 'open', 'high', 'low', 'close', 'volume'].
    """
    if not api_key or api_key == "your_twelvedata_api_key_here":
        raise ValueError("TWELVEDATA_API_KEY is missing or not configured.")

    params = {
        "symbol": symbol,
        "interval": interval,
        "outputsize": outputsize,
        "apikey": api_key,
        "timezone": "UTC",
        "format": "JSON",
    }

    response = requests.get(TWELVEDATA_TIME_SERIES_URL, params=params, timeout=timeout)
    response.raise_for_status()
    payload = response.json()

    if payload.get("status") == "error":
        code = payload.get("code", "unknown")
        message = payload.get("message", "Unknown Twelve Data API error")
        raise RuntimeError(f"Twelve Data API error ({code}): {message}")

    values = payload.get("values")
    if not values or not isinstance(values, list):
        raise RuntimeError("Twelve Data returned no candle values.")

    df = pd.DataFrame(values)
    df["datetime"] = pd.to_datetime(df["datetime"], utc=True)

    for col in ("open", "high", "low", "close"):
        df[col] = pd.to_numeric(df[col], errors="coerce")

    if "volume" in df.columns:
        df["volume"] = pd.to_numeric(df["volume"], errors="coerce").fillna(0.0)
    else:
        df["volume"] = 0.0

    df = df.dropna(subset=["datetime", "open", "high", "low", "close"])
    df = df.sort_values("datetime", ascending=True).reset_index(drop=True)

    # Drop the latest bar if its candle window has not closed yet.
    interval_delta = timedelta(minutes=_parse_interval_minutes(interval))
    current_utc = now_utc or datetime.now(timezone.utc)
    if not df.empty:
        latest_open = df.iloc[-1]["datetime"].to_pydatetime()
        if current_utc < latest_open + interval_delta:
            df = df.iloc[:-1].reset_index(drop=True)

    return df[["datetime", "open", "high", "low", "close", "volume"]]

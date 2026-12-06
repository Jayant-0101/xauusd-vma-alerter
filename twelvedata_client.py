"""Twelve Data REST API client for fetching closed OHLCV candlesticks."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
import time
from typing import Optional

import pandas as pd
import requests
from requests.adapters import HTTPAdapter

TWELVEDATA_TIME_SERIES_URL = "https://api.twelvedata.com/time_series"

_SESSION = requests.Session()
_SESSION.mount("https://", HTTPAdapter(pool_connections=4, pool_maxsize=4))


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


def _parse_candles_payload(
    payload: dict,
    interval_delta: timedelta,
    current_utc: datetime,
) -> pd.DataFrame:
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
    if not df.empty:
        latest_open = df.iloc[-1]["datetime"].to_pydatetime()
        if current_utc < latest_open + interval_delta:
            df = df.iloc[:-1].reset_index(drop=True)

    return df[["datetime", "open", "high", "low", "close", "volume"]]


def fetch_closed_candles(
    api_key: str,
    symbol: str = "XAU/USD",
    interval: str = "15min",
    outputsize: int = 100,
    timeout: int = 8,
    now_utc: Optional[datetime] = None,
    expected_latest_open: Optional[datetime] = None,
    max_retries: int = 2,
    retry_delay_seconds: float = 1.5,
) -> pd.DataFrame:
    """Fetch time-series candles from Twelve Data and drop any unclosed bar.

    Uses a persistent HTTP session for fast TLS reuse and optionally retries
    briefly if the just-closed bar has not been published by the API yet.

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

    interval_delta = timedelta(minutes=_parse_interval_minutes(interval))
    last_exc: Optional[Exception] = None

    for attempt in range(max_retries + 1):
        try:
            response = _SESSION.get(TWELVEDATA_TIME_SERIES_URL, params=params, timeout=timeout)
            response.raise_for_status()
            payload = response.json()
            current_utc = now_utc or datetime.now(timezone.utc)
            df = _parse_candles_payload(payload, interval_delta, current_utc)

            if (
                expected_latest_open is not None
                and not df.empty
                and df.iloc[-1]["datetime"].to_pydatetime() < expected_latest_open
                and attempt < max_retries
            ):
                time.sleep(retry_delay_seconds)
                continue

            return df
        except (requests.RequestException, ValueError) as exc:
            last_exc = exc
            if attempt < max_retries:
                time.sleep(retry_delay_seconds)
                continue
            raise

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("Failed to fetch candles from Twelve Data.")

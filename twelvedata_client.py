"""Market data client for closed OHLCV candlesticks (biquote tick-volume primary + Twelve Data fallback)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
import time
from typing import Optional, Tuple
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from requests.adapters import HTTPAdapter

TWELVEDATA_TIME_SERIES_URL = "https://api.twelvedata.com/time_series"
BIQUOTE_OHLC_URL_TEMPLATE = "https://biquote.io/api/{symbol}/ohlc"

_NY_TZ = ZoneInfo("America/New_York")

_SESSION = requests.Session()
_SESSION.mount("https://", HTTPAdapter(pool_connections=4, pool_maxsize=4))


def _parse_interval_minutes(interval: str) -> int:
    """Convert interval strings like '15min', '15m', or '1h' into minutes."""
    match = re.fullmatch(r"(\d+)\s*(min|m|h|day|d|week|w)", interval.strip().lower())
    if not match:
        raise ValueError(f"Unsupported interval format: {interval!r}")
    value = int(match.group(1))
    unit = match.group(2)
    if unit in ("min", "m"):
        return value
    if unit == "h":
        return value * 60
    if unit in ("day", "d"):
        return value * 1440
    return value * 10080


def _to_biquote_symbol(symbol: str) -> str:
    """Convert 'XAU/USD' style symbols to 'XAUUSD'."""
    return symbol.replace("/", "").replace(" ", "").upper()


def _to_biquote_interval(interval: str) -> str:
    """Convert Twelve Data intervals like '15min' to biquote intervals like '15m'."""
    norm = interval.strip().lower()
    if norm.endswith("min"):
        return f"{norm[:-3]}m"
    if norm.endswith("day"):
        return f"{norm[:-3]}d"
    if norm.endswith("week"):
        return f"{norm[:-4]}w"
    return norm


def is_fx_metal_symbol(symbol: str) -> bool:
    """Return True for spot metals/FX pairs that follow NY 17:00-18:00 rollover & weekend closure."""
    clean = _to_biquote_symbol(symbol)
    return clean.startswith(("XAU", "XAG")) or (len(clean) == 6 and clean.isalpha())


def filter_closed_market_bars(df: pd.DataFrame, symbol: str = "XAU/USD") -> pd.DataFrame:
    """Drop synthetic bars during NY market closure (Fri 17:00 - Sun 18:00 ET & daily 17:00-18:00 ET)."""
    if df.empty or not is_fx_metal_symbol(symbol):
        return df

    et_times = df["datetime"].dt.tz_convert(_NY_TZ)
    wd = et_times.dt.day_of_week  # Mon=0 .. Sun=6
    hm = et_times.dt.hour * 60 + et_times.dt.minute

    weekend_closed = ((wd == 4) & (hm >= 17 * 60)) | (wd == 5) | ((wd == 6) & (hm < 18 * 60))
    daily_break = (hm >= 17 * 60) & (hm < 18 * 60)
    filtered = df[~(weekend_closed | daily_break)].reset_index(drop=True)
    return filtered


def _drop_unclosed_tail(
    df: pd.DataFrame,
    interval_delta: timedelta,
    current_utc: datetime,
) -> pd.DataFrame:
    """Drop any trailing bar whose candle window has not closed yet."""
    if df.empty:
        return df
    bar_closes = df["datetime"] + interval_delta
    return df[bar_closes <= pd.Timestamp(current_utc)].reset_index(drop=True)


def _parse_candles_payload(
    payload: dict,
    interval_delta: timedelta,
    current_utc: datetime,
    symbol: str = "XAU/USD",
    filter_market_closures: bool = True,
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

    if filter_market_closures:
        df = filter_closed_market_bars(df, symbol=symbol)

    df = _drop_unclosed_tail(df, interval_delta=interval_delta, current_utc=current_utc)
    return df[["datetime", "open", "high", "low", "close", "volume"]]


def _parse_biquote_payload(
    payload: dict,
    interval_delta: timedelta,
    current_utc: datetime,
    symbol: str = "XAU/USD",
    filter_market_closures: bool = True,
) -> pd.DataFrame:
    bars = payload.get("bars") if isinstance(payload, dict) else None
    if not bars or not isinstance(bars, list):
        raise RuntimeError("biquote returned no candle bars.")

    df = pd.DataFrame(bars)
    if "openTime" not in df.columns:
        raise RuntimeError("biquote payload missing 'openTime'.")

    df["datetime"] = pd.to_datetime(df["openTime"], utc=True)
    for col in ("open", "high", "low", "close"):
        df[col] = pd.to_numeric(df[col], errors="coerce")

    if "tickVolume" in df.columns:
        tick_vol = pd.to_numeric(df["tickVolume"], errors="coerce").fillna(0.0)
    else:
        tick_vol = pd.Series(0.0, index=df.index)

    if "volume" in df.columns:
        raw_vol = pd.to_numeric(df["volume"], errors="coerce").fillna(0.0)
    else:
        raw_vol = pd.Series(0.0, index=df.index)

    df["volume"] = tick_vol.where(tick_vol > 0, raw_vol)

    if "isOpen" in df.columns:
        df = df[~df["isOpen"].fillna(False).astype(bool)]

    df = df.dropna(subset=["datetime", "open", "high", "low", "close"])
    df = df.sort_values("datetime", ascending=True).reset_index(drop=True)

    if filter_market_closures:
        df = filter_closed_market_bars(df, symbol=symbol)

    df = _drop_unclosed_tail(df, interval_delta=interval_delta, current_utc=current_utc)
    return df[["datetime", "open", "high", "low", "close", "volume"]]


def fetch_biquote_candles(
    symbol: str = "XAU/USD",
    interval: str = "15min",
    outputsize: int = 500,
    timeout: int = 8,
    now_utc: Optional[datetime] = None,
    expected_latest_open: Optional[datetime] = None,
    max_retries: int = 2,
    retry_delay_seconds: float = 1.5,
) -> pd.DataFrame:
    """Fetch closed OHLCV candlesticks with real MT5/broker tickVolume from biquote.io."""
    bq_symbol = _to_biquote_symbol(symbol)
    bq_interval = _to_biquote_interval(interval)
    url = BIQUOTE_OHLC_URL_TEMPLATE.format(symbol=bq_symbol)
    params = {
        "interval": bq_interval,
        "limit": max(outputsize, 200),
    }

    interval_delta = timedelta(minutes=_parse_interval_minutes(interval))
    last_exc: Optional[Exception] = None

    for attempt in range(max_retries + 1):
        try:
            response = _SESSION.get(url, params=params, timeout=timeout)
            response.raise_for_status()
            payload = response.json()
            current_utc = now_utc or datetime.now(timezone.utc)
            df = _parse_biquote_payload(
                payload,
                interval_delta=interval_delta,
                current_utc=current_utc,
                symbol=symbol,
            )
            if df.empty:
                raise RuntimeError("biquote returned 0 closed bars.")

            if (
                expected_latest_open is not None
                and df.iloc[-1]["datetime"].to_pydatetime() < expected_latest_open
                and attempt < max_retries
            ):
                time.sleep(retry_delay_seconds)
                continue

            return df
        except (requests.RequestException, ValueError, RuntimeError) as exc:
            last_exc = exc
            if attempt < max_retries:
                time.sleep(retry_delay_seconds)
                continue
            raise

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("Failed to fetch candles from biquote.io.")


def fetch_closed_candles(
    api_key: str,
    symbol: str = "XAU/USD",
    interval: str = "15min",
    outputsize: int = 500,
    timeout: int = 8,
    now_utc: Optional[datetime] = None,
    expected_latest_open: Optional[datetime] = None,
    max_retries: int = 2,
    retry_delay_seconds: float = 1.5,
) -> pd.DataFrame:
    """Fetch time-series candles from Twelve Data, dropping weekend noise and unclosed bars.

    Returns a DataFrame sorted oldest-to-newest with columns:
    ['datetime', 'open', 'high', 'low', 'close', 'volume'].
    """
    if not api_key or api_key == "your_twelvedata_api_key_here":
        raise ValueError("TWELVEDATA_API_KEY is missing or not configured.")

    params = {
        "symbol": symbol,
        "interval": interval,
        "outputsize": max(outputsize, 500),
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
            df = _parse_candles_payload(
                payload,
                interval_delta=interval_delta,
                current_utc=current_utc,
                symbol=symbol,
            )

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


def fetch_candles_with_source(
    api_key: str = "",
    symbol: str = "XAU/USD",
    interval: str = "15min",
    outputsize: int = 500,
    data_source: str = "auto",
    timeout: int = 8,
    now_utc: Optional[datetime] = None,
    expected_latest_open: Optional[datetime] = None,
    max_retries: int = 2,
    retry_delay_seconds: float = 1.5,
) -> Tuple[pd.DataFrame, str]:
    """Fetch closed OHLCV candles from biquote (tickVolume) with Twelve Data fallback.

    Returns (df, source_name) where source_name is 'biquote' or 'twelvedata'.
    """
    source = (data_source or "auto").strip().lower()
    if source == "twelvedata":
        df = fetch_closed_candles(
            api_key=api_key,
            symbol=symbol,
            interval=interval,
            outputsize=outputsize,
            timeout=timeout,
            now_utc=now_utc,
            expected_latest_open=expected_latest_open,
            max_retries=max_retries,
            retry_delay_seconds=retry_delay_seconds,
        )
        return df, "twelvedata"

    if source == "biquote":
        df = fetch_biquote_candles(
            symbol=symbol,
            interval=interval,
            outputsize=outputsize,
            timeout=timeout,
            now_utc=now_utc,
            expected_latest_open=expected_latest_open,
            max_retries=max_retries,
            retry_delay_seconds=retry_delay_seconds,
        )
        return df, "biquote"

    # auto: prefer biquote (real tickVolume & no weekend bars), fall back to Twelve Data
    try:
        df = fetch_biquote_candles(
            symbol=symbol,
            interval=interval,
            outputsize=outputsize,
            timeout=timeout,
            now_utc=now_utc,
            expected_latest_open=expected_latest_open,
            max_retries=max_retries,
            retry_delay_seconds=retry_delay_seconds,
        )
        return df, "biquote"
    except Exception as bq_exc:
        if api_key and api_key != "your_twelvedata_api_key_here":
            df = fetch_closed_candles(
                api_key=api_key,
                symbol=symbol,
                interval=interval,
                outputsize=outputsize,
                timeout=timeout,
                now_utc=now_utc,
                expected_latest_open=expected_latest_open,
                max_retries=max_retries,
                retry_delay_seconds=retry_delay_seconds,
            )
            return df, "twelvedata"
        raise bq_exc

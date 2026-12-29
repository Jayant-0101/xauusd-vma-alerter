"""Exact Python translation of the VWEMA (VMA) core math and color state."""

from __future__ import annotations

from typing import Any, Dict

import numpy as np
import pandas as pd


def evaluate_vma(
    df: pd.DataFrame,
    length: int = 21,
    vol_len: int = 21,
    min_alpha_mul: float = 0.3,
    max_alpha_mul: float = 3.0,
    slope_lookback: int = 3,
    smooth_len: int = 1,
) -> Dict[str, Any]:
    """Compute VWEMA and detect Red/Green color flips on the latest closed candle.

    Mirrors the Pine Script v5 core:
      avgVol    = ta.sma(volume, volLen)
      volRatio  = avgVol > 0 ? volume / avgVol : 1.0
      alphaMul  = math.max(minAlphaMul, math.min(maxAlphaMul, volRatio))
      baseAlpha = 2.0 / (length + 1)
      alpha     = math.min(0.95, baseAlpha * alphaMul)
      vwema    := na(vwema[1]) ? close : vwema[1] + alpha * (close - vwema[1])
      isGreen   = vwema > vwema[slopeLookback]
    """
    if df is None or len(df) < 4:
        raise ValueError("At least 4 closed candles are required to evaluate VWEMA.")

    data = df.copy().reset_index(drop=True)
    closes = data["close"].to_numpy(dtype=float)
    volumes = (
        data["volume"].to_numpy(dtype=float)
        if "volume" in data.columns
        else np.zeros(len(data), dtype=float)
    )

    avg_vol = pd.Series(volumes).rolling(window=vol_len, min_periods=vol_len).mean().to_numpy()
    vol_ratio = np.divide(
        volumes,
        avg_vol,
        out=np.ones_like(volumes, dtype=float),
        where=(~np.isnan(avg_vol)) & (avg_vol > 0),
    )
    alpha_mul = np.clip(vol_ratio, min_alpha_mul, max_alpha_mul)
    base_alpha = 2.0 / (length + 1.0)
    alpha = np.minimum(0.95, base_alpha * alpha_mul)

    vwema_raw = np.empty(len(closes), dtype=float)
    vwema_raw[0] = closes[0]
    for i in range(1, len(closes)):
        vwema_raw[i] = vwema_raw[i - 1] + alpha[i] * (closes[i] - vwema_raw[i - 1])

    if smooth_len > 1:
        vwema = pd.Series(vwema_raw).ewm(span=smooth_len, adjust=False).mean().to_numpy()
    else:
        vwema = vwema_raw

    data["vwema_raw"] = vwema_raw
    data["vwema"] = vwema
    data["is_green"] = data["vwema"] > data["vwema"].shift(slope_lookback)
    data["vma_color"] = np.where(data["is_green"], "GREEN", "RED")

    curr_row = data.iloc[-1]
    prev_row = data.iloc[-2]

    curr_color = str(curr_row["vma_color"])
    prev_color = str(prev_row["vma_color"])

    if prev_color == "RED" and curr_color == "GREEN":
        signal = "BULLISH"
    elif prev_color == "GREEN" and curr_color == "RED":
        signal = "BEARISH"
    else:
        signal = None

    candle_dt = curr_row["datetime"]
    candle_time = (
        candle_dt.isoformat() if hasattr(candle_dt, "isoformat") else str(candle_dt)
    )

    return {
        "df": data,
        "candle_time": candle_time,
        "close": float(curr_row["close"]),
        "low": float(curr_row["low"]),
        "high": float(curr_row["high"]),
        "vwema": float(curr_row["vwema"]),
        "prev_vwema": float(prev_row["vwema"]),
        "curr_color": curr_color,
        "prev_color": prev_color,
        "signal": signal,
    }

"""Headless TradingView-style candlestick + VWEMA chart renderer."""

from __future__ import annotations

import io
from typing import Optional

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd


def render_vma_chart(
    df: pd.DataFrame,
    symbol: str,
    timeframe: str,
    signal: Optional[str],
    curr_color: str,
    close_price: float,
    vwema_value: float,
    candle_time: str,
    bars: int = 60,
) -> bytes:
    """Render the latest closed candles + color-coded VWEMA line to PNG bytes."""
    plot_df = df.tail(bars).reset_index(drop=True)
    n = len(plot_df)
    x = np.arange(n, dtype=float)

    opens = plot_df["open"].to_numpy(dtype=float)
    highs = plot_df["high"].to_numpy(dtype=float)
    lows = plot_df["low"].to_numpy(dtype=float)
    closes = plot_df["close"].to_numpy(dtype=float)
    volumes = (
        plot_df["volume"].to_numpy(dtype=float)
        if "volume" in plot_df.columns
        else np.zeros(n, dtype=float)
    )
    vwema = plot_df["vwema"].to_numpy(dtype=float)
    colors = plot_df["vma_color"].astype(str).to_numpy()

    has_volume = np.any(volumes > 0)

    fig = plt.figure(figsize=(10, 5.6), dpi=140, facecolor="#131722")
    if has_volume:
        gs = fig.add_gridspec(2, 1, height_ratios=[4.2, 1.0], hspace=0.06)
        ax = fig.add_subplot(gs[0])
        ax_vol = fig.add_subplot(gs[1], sharex=ax)
    else:
        ax = fig.add_subplot(1, 1, 1)
        ax_vol = None

    ax.set_facecolor("#131722")
    ax.grid(True, color="#1e222d", linewidth=0.7, linestyle="-")
    ax.tick_params(colors="#9ca3af", labelsize=8.5)
    ax.yaxis.tick_right()
    ax.yaxis.set_label_position("right")
    for spine in ax.spines.values():
        spine.set_color("#2a2e39")

    # Candlesticks
    up = closes >= opens
    candle_colors = np.where(up, "#26a69a", "#ef5350")
    ax.vlines(x, lows, highs, color=candle_colors, linewidth=1.0, zorder=2)

    body_bottom = np.minimum(opens, closes)
    body_height = np.maximum(np.abs(closes - opens), (highs.max() - lows.min()) * 0.0015)
    ax.bar(x, body_height, bottom=body_bottom, width=0.62, color=candle_colors, linewidth=0, zorder=3)

    # Color-coded VWEMA line (segment by segment)
    for i in range(1, n):
        seg_color = "#22c55e" if colors[i] == "GREEN" else "#ef4444"
        ax.plot(x[i - 1 : i + 1], vwema[i - 1 : i + 1], color=seg_color, linewidth=2.2, zorder=4)

    # Latest close horizontal reference line + price pill
    accent = "#22c55e" if curr_color == "GREEN" else "#ef4444"
    ax.axhline(close_price, color=accent, linestyle="--", linewidth=0.9, alpha=0.75, zorder=1)
    ax.annotate(
        f" {close_price:.2f} ",
        xy=(1.0, close_price),
        xycoords=("axes fraction", "data"),
        va="center",
        ha="left",
        fontsize=8.5,
        fontweight="bold",
        color="#ffffff",
        bbox=dict(boxstyle="round,pad=0.22", facecolor=accent, edgecolor="none"),
    )

    # Flip marker on the latest closed candle
    price_span = max(highs.max() - lows.min(), 1e-6)
    if signal == "BULLISH":
        ax.scatter(
            [x[-1]],
            [lows[-1] - price_span * 0.04],
            marker="^",
            s=95,
            color="#22c55e",
            edgecolors="#ffffff",
            linewidths=0.7,
            zorder=5,
        )
    elif signal == "BEARISH":
        ax.scatter(
            [x[-1]],
            [highs[-1] + price_span * 0.04],
            marker="v",
            s=95,
            color="#ef4444",
            edgecolors="#ffffff",
            linewidths=0.7,
            zorder=5,
        )

    # Expand y-limits slightly for marker headroom
    y_min = min(lows.min(), vwema.min()) - price_span * 0.09
    y_max = max(highs.max(), vwema.max()) + price_span * 0.09
    ax.set_ylim(y_min, y_max)
    ax.set_xlim(-1, n + 0.8)

    # Volume bars
    if ax_vol is not None:
        ax_vol.set_facecolor("#131722")
        ax_vol.grid(True, color="#1e222d", linewidth=0.6)
        ax_vol.bar(x, volumes, width=0.62, color=candle_colors, alpha=0.55, zorder=2)
        ax_vol.tick_params(colors="#9ca3af", labelsize=8)
        ax_vol.yaxis.tick_right()
        ax_vol.set_yticks([])
        for spine in ax_vol.spines.values():
            spine.set_color("#2a2e39")
        plt.setp(ax.get_xticklabels(), visible=False)
        tick_ax = ax_vol
    else:
        tick_ax = ax

    # X-axis timestamps (UTC)
    step = max(1, n // 7)
    tick_idx = list(range(0, n, step))
    if (n - 1) not in tick_idx:
        tick_idx.append(n - 1)
    dt_series = pd.to_datetime(plot_df["datetime"], utc=True)
    tick_labels = [dt_series.iloc[idx].strftime("%m-%d %H:%M") for idx in tick_idx]
    tick_ax.set_xticks(tick_idx)
    tick_ax.set_xticklabels(tick_labels, rotation=0, ha="center", fontsize=8, color="#9ca3af")

    # Title
    sig_text = f"{signal} FLIP" if signal in ("BULLISH", "BEARISH") else f"VMA {curr_color}"
    title_str = (
        f"{symbol} ({timeframe})  •  {sig_text}  |  "
        f"Close: {close_price:.2f}  |  VWEMA: {vwema_value:.2f}"
    )
    ax.set_title(title_str, color="#f3f4f6", fontsize=11.5, fontweight="bold", loc="left", pad=10)
    ax.text(
        1.0,
        1.02,
        f"Closed UTC: {candle_time[:19].replace('T', ' ')}",
        transform=ax.transAxes,
        ha="right",
        va="bottom",
        fontsize=8.5,
        color="#9ca3af",
    )

    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", facecolor=fig.get_facecolor(), pad_inches=0.18)
    plt.close(fig)
    buf.seek(0)
    return buf.read()

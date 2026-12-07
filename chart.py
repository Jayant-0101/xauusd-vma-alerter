"""Headless TradingView-style candlestick + VWEMA chart renderer."""

from __future__ import annotations

import io
from typing import Optional

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter, MaxNLocator
import numpy as np
import pandas as pd


def _resolve_pill_positions(
    close_price: float,
    vwema_value: float,
    y_min: float,
    y_max: float,
) -> tuple[float, float, bool]:
    """Return non-overlapping y-positions for (close_label_y, vwema_label_y, nudged)."""
    span = max(y_max - y_min, 1e-6)
    min_gap = span * 0.07
    if abs(close_price - vwema_value) >= min_gap:
        return close_price, vwema_value, False

    mid = 0.5 * (close_price + vwema_value)
    half = 0.5 * min_gap
    if close_price >= vwema_value:
        c_y = mid + half
        v_y = mid - half
    else:
        v_y = mid + half
        c_y = mid - half

    margin = span * 0.03
    c_y = float(np.clip(c_y, y_min + margin, y_max - margin))
    v_y = float(np.clip(v_y, y_min + margin, y_max - margin))
    return c_y, v_y, True


def render_vma_chart(
    df: pd.DataFrame,
    symbol: str,
    timeframe: str,
    signal: Optional[str],
    curr_color: str,
    close_price: float,
    vwema_value: float,
    candle_time: str,
    bars: int = 120,
    source_label: str = "",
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

    has_volume = bool(np.any(volumes > 0))

    fig = plt.figure(figsize=(11.2, 6.2), dpi=140, facecolor="#131722")
    if has_volume:
        gs = fig.add_gridspec(2, 1, height_ratios=[4.4, 1.0], hspace=0.06)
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
    ax.yaxis.set_major_locator(MaxNLocator(nbins=8))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda val, _: f"{val:,.2f}"))
    for spine in ax.spines.values():
        spine.set_color("#2a2e39")

    # Candlesticks
    up = closes >= opens
    candle_colors = np.where(up, "#26a69a", "#ef5350")
    last_candle_color = "#26a69a" if up[-1] else "#ef5350"
    ax.vlines(x, lows, highs, color=candle_colors, linewidth=1.0, zorder=2)

    data_min = float(min(lows.min(), vwema.min()))
    data_max = float(max(highs.max(), vwema.max()))
    full_span = max(data_max - data_min, 1e-6)

    body_bottom = np.minimum(opens, closes)
    body_height = np.maximum(np.abs(closes - opens), full_span * 0.0015)
    ax.bar(x, body_height, bottom=body_bottom, width=0.62, color=candle_colors, linewidth=0, zorder=3)

    # Color-coded VWEMA line (segment by segment)
    for i in range(1, n):
        seg_color = "#22c55e" if colors[i] == "GREEN" else "#ef4444"
        ax.plot(x[i - 1 : i + 1], vwema[i - 1 : i + 1], color=seg_color, linewidth=2.2, zorder=4)

    # Expand y-limits for clean headroom and marker spacing
    pad_low = full_span * (0.11 if signal == "BULLISH" else 0.08)
    pad_high = full_span * (0.11 if signal == "BEARISH" else 0.08)
    y_min = data_min - pad_low
    y_max = data_max + pad_high
    ax.set_ylim(y_min, y_max)
    ax.set_xlim(-1, n + 0.8)

    # Latest close & VWEMA horizontal references + non-overlapping right-edge price pills
    accent = "#22c55e" if curr_color == "GREEN" else "#ef4444"
    ax.axhline(close_price, color="#64748b", linestyle="--", linewidth=0.85, alpha=0.8, zorder=1)
    ax.plot(
        [x[-1], n + 0.8],
        [vwema_value, vwema_value],
        color=accent,
        linestyle=":",
        linewidth=0.95,
        alpha=0.85,
        zorder=1,
    )

    close_lbl_y, vwema_lbl_y, nudged = _resolve_pill_positions(
        close_price=close_price,
        vwema_value=vwema_value,
        y_min=y_min,
        y_max=y_max,
    )

    # Suppress y-tick labels that would collide behind right-edge price pills (keep gridlines)
    y_span = max(y_max - y_min, 1e-6)
    raw_ticks = [t for t in MaxNLocator(nbins=8).tick_values(y_min, y_max) if y_min <= t <= y_max]
    ax.set_yticks(raw_ticks)
    pill_clearance = y_span * 0.048
    y_tick_labels = [
        ""
        if (abs(t - close_lbl_y) < pill_clearance or abs(t - vwema_lbl_y) < pill_clearance)
        else f"{t:,.2f}"
        for t in raw_ticks
    ]
    ax.set_yticklabels(y_tick_labels)

    ax.annotate(
        f" {vwema_value:,.2f} ",
        xy=(1.0, vwema_value),
        xytext=(1.012 if nudged else 1.005, vwema_lbl_y),
        xycoords=("axes fraction", "data"),
        textcoords=("axes fraction", "data"),
        va="center",
        ha="left",
        fontsize=8.2,
        fontweight="bold",
        color="#ffffff",
        arrowprops=(dict(arrowstyle="-", color=accent, lw=0.8) if nudged else None),
        bbox=dict(boxstyle="round,pad=0.22", facecolor=accent, edgecolor="none"),
        clip_on=False,
        zorder=10,
    )
    ax.annotate(
        f" {close_price:,.2f} ",
        xy=(1.0, close_price),
        xytext=(1.012 if nudged else 1.005, close_lbl_y),
        xycoords=("axes fraction", "data"),
        textcoords=("axes fraction", "data"),
        va="center",
        ha="left",
        fontsize=8.2,
        fontweight="bold",
        color="#ffffff",
        arrowprops=(dict(arrowstyle="-", color=last_candle_color, lw=0.8) if nudged else None),
        bbox=dict(
            boxstyle="round,pad=0.22",
            facecolor="#1e293b",
            edgecolor=last_candle_color,
            linewidth=1.1,
        ),
        clip_on=False,
        zorder=10,
    )

    # Flip marker on the latest closed candle
    if signal == "BULLISH":
        ax.scatter(
            [x[-1]],
            [lows[-1] - full_span * 0.04],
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
            [highs[-1] + full_span * 0.04],
            marker="v",
            s=95,
            color="#ef4444",
            edgecolors="#ffffff",
            linewidths=0.7,
            zorder=5,
        )

    # Volume bars
    if ax_vol is not None:
        ax_vol.set_facecolor("#131722")
        ax_vol.grid(True, color="#1e222d", linewidth=0.6)
        ax_vol.bar(x, volumes, width=0.62, color=candle_colors, alpha=0.55, zorder=2)
        ax_vol.set_ylim(0, float(volumes.max()) * 1.18)
        ax_vol.tick_params(colors="#9ca3af", labelsize=7.8)
        ax_vol.yaxis.tick_right()
        ax_vol.yaxis.set_major_locator(MaxNLocator(nbins=3))
        ax_vol.yaxis.set_major_formatter(FuncFormatter(lambda val, _: f"{val:,.0f}"))
        ax_vol.text(
            0.008,
            0.84,
            "Tick Volume",
            transform=ax_vol.transAxes,
            ha="left",
            va="top",
            fontsize=7.8,
            color="#9ca3af",
        )
        for spine in ax_vol.spines.values():
            spine.set_color("#2a2e39")
        ax.tick_params(labelbottom=False)
        tick_ax = ax_vol
    else:
        tick_ax = ax

    # X-axis timestamps (UTC) without label collision near the final candle
    step = max(1, n // 8)
    tick_idx = list(range(0, n, step))
    min_tick_gap = max(2, int(step * 0.65))
    if (n - 1) - tick_idx[-1] < min_tick_gap:
        tick_idx[-1] = n - 1
    elif (n - 1) != tick_idx[-1]:
        tick_idx.append(n - 1)

    dt_series = pd.to_datetime(plot_df["datetime"], utc=True)
    tick_labels = [dt_series.iloc[idx].strftime("%m-%d %H:%M") for idx in tick_idx]
    tick_ax.set_xticks(tick_idx)
    tick_ax.set_xticklabels(tick_labels, rotation=0, ha="center", fontsize=8, color="#9ca3af")

    # Two-row non-overlapping header
    sig_text = f"{signal} FLIP" if signal in ("BULLISH", "BEARISH") else f"VMA {curr_color}"
    title_str = (
        f"{symbol} ({timeframe})  •  {sig_text}  |  "
        f"Close: {close_price:,.2f}  |  VWEMA: {vwema_value:,.2f}"
    )
    ax.text(
        0.0,
        1.075,
        title_str,
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        color="#f3f4f6",
        fontsize=11.5,
        fontweight="bold",
    )
    vol_mode = "Tick Volume" if has_volume else "No Volume"
    src_part = f" ({source_label})" if source_label else ""
    ax.text(
        0.0,
        1.018,
        f"Bars: {n}  |  {vol_mode}{src_part}",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=8.3,
        color="#9ca3af",
    )
    ax.text(
        1.0,
        1.018,
        f"Closed UTC: {candle_time[:19].replace('T', ' ')}",
        transform=ax.transAxes,
        ha="right",
        va="bottom",
        fontsize=8.3,
        color="#9ca3af",
    )

    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", facecolor=fig.get_facecolor(), pad_inches=0.22)
    plt.close(fig)
    buf.seek(0)
    return buf.read()

"""MT5 Gatekeeper Firebase Realtime Database updater.

Updates `/gatekeeper.json` to open/close MT5 trading windows and publishes rich
VMA flip alerts (with compressed chart image previews) to `/gatekeeper_alerts/`
for custom-sound heads-up notifications and the in-app Alerts dashboard.

Environment variables (add to your `.env`):
    FIREBASE_DB_URL=https://YOUR_PROJECT_ID-default-rtdb.YOUR_REGION.firebasedatabase.app
    # Optional if your Realtime Database rules require auth (Database Secret / ID token):
    FIREBASE_AUTH_TOKEN=
"""

from __future__ import annotations

import base64
import io
import logging
import os
import sys
import time
from typing import Any, Dict, Optional

import requests

logger = logging.getLogger("mt5-gatekeeper")

DEFAULT_WINDOW_SECONDS = 1800  # 30 minutes
MAX_HISTORY_ALERTS = 15
MAX_HISTORY_CHARTS = 5


def compress_chart_to_base64(
    chart_png: Optional[bytes],
    max_width: int = 960,
    jpeg_quality: int = 72,
) -> str:
    """Compress a rendered PNG chart into a compact JPEG base64 string (~25-45 KB)."""
    if not chart_png:
        return ""
    try:
        from PIL import Image

        with Image.open(io.BytesIO(chart_png)) as img:
            rgb = img.convert("RGB")
            if rgb.width > max_width:
                ratio = max_width / float(rgb.width)
                rgb = rgb.resize((max_width, max(1, int(rgb.height * ratio))), Image.LANCZOS)
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=jpeg_quality, optimize=True)
            return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as exc:
        logger.warning("Chart compression skipped (fallback to PNG/none): %s", exc)
        # Only fall back to raw PNG if reasonably small (< 120 KB)
        if len(chart_png) <= 120_000:
            return base64.b64encode(chart_png).decode("ascii")
        return ""


def _firebase_config(
    firebase_db_url: Optional[str],
    auth_token: Optional[str],
) -> tuple[str, Optional[Dict[str, str]]]:
    base_url = (firebase_db_url or os.getenv("FIREBASE_DB_URL", "")).strip().rstrip("/")
    if not base_url:
        raise ValueError("FIREBASE_DB_URL is not set.")
    token = (auth_token if auth_token is not None else os.getenv("FIREBASE_AUTH_TOKEN", "")).strip()
    params = {"auth": token} if token else None
    return base_url, params


def update_gatekeeper(
    signal: str,
    window_seconds: int = DEFAULT_WINDOW_SECONDS,
    firebase_db_url: Optional[str] = None,
    auth_token: Optional[str] = None,
    timeout: int = 8,
) -> Dict[str, Any]:
    """Send HTTP PUT to `/gatekeeper.json` to open a trading window in MT5 Gatekeeper."""
    base_url, params = _firebase_config(firebase_db_url, auth_token)
    now_epoch = int(time.time())
    unlock_until = now_epoch + max(0, int(window_seconds)) if window_seconds > 0 else 0

    payload: Dict[str, Any] = {
        "unlock_until": unlock_until,
        "signal": str(signal).strip(),
        "updated_at": now_epoch,
    }

    response = requests.put(f"{base_url}/gatekeeper.json", params=params, json=payload, timeout=timeout)
    response.raise_for_status()
    logger.info(
        "Gatekeeper updated: signal=%s unlock_until=%d (window=%ds)",
        payload["signal"],
        payload["unlock_until"],
        max(0, int(window_seconds)),
    )
    return response.json()


def publish_signal_alert(
    signal: str,
    symbol: str = "XAU/USD",
    timeframe: str = "5m",
    curr_color: str = "",
    prev_color: str = "",
    close_price: float = 0.0,
    vwema_value: float = 0.0,
    candle_time: str = "",
    chart_png: Optional[bytes] = None,
    window_seconds: int = DEFAULT_WINDOW_SECONDS,
    is_test: bool = False,
    firebase_db_url: Optional[str] = None,
    auth_token: Optional[str] = None,
    timeout: int = 10,
) -> Dict[str, Any]:
    """Push a rich VMA flip alert + compressed chart image to `/gatekeeper_alerts/`."""
    base_url, params = _firebase_config(firebase_db_url, auth_token)
    now_epoch = int(time.time())
    alert_id = f"{now_epoch}_{'test_' if is_test else ''}{str(signal).strip().lower()}"
    chart_b64 = compress_chart_to_base64(chart_png)

    alert_payload: Dict[str, Any] = {
        "id": alert_id,
        "signal": str(signal).strip(),
        "symbol": str(symbol).strip(),
        "timeframe": str(timeframe).strip(),
        "curr_color": str(curr_color).strip(),
        "prev_color": str(prev_color).strip(),
        "close_price": round(float(close_price), 4),
        "vwema_value": round(float(vwema_value), 4),
        "candle_time": str(candle_time).strip(),
        "timestamp": now_epoch,
        "window_seconds": max(0, int(window_seconds)),
        "is_test": bool(is_test),
        "chart_b64": chart_b64,
    }

    # Update latest atomically for instant notification chime & chart popup
    r_latest = requests.put(
        f"{base_url}/gatekeeper_alerts/latest.json",
        params=params,
        json=alert_payload,
        timeout=timeout,
    )
    r_latest.raise_for_status()

    # Append to history and prune old entries/charts so RTDB stays lean
    requests.put(
        f"{base_url}/gatekeeper_alerts/history/{alert_id}.json",
        params=params,
        json=alert_payload,
        timeout=timeout,
    ).raise_for_status()

    _prune_alert_history(base_url, params, timeout=timeout)

    logger.info(
        "Published gatekeeper alert id=%s signal=%s chart_kb=%.1f",
        alert_id,
        alert_payload["signal"],
        len(chart_b64) * 0.75 / 1024.0,
    )
    return alert_payload


def _prune_alert_history(
    base_url: str,
    params: Optional[Dict[str, str]],
    timeout: int = 8,
) -> None:
    try:
        resp = requests.get(
            f"{base_url}/gatekeeper_alerts/history.json",
            params={**(params or {}), "shallow": "true"},
            timeout=timeout,
        )
        if resp.status_code != 200 or not isinstance(resp.json(), dict):
            return
        keys = sorted(resp.json().keys(), reverse=True)
        for old_key in keys[MAX_HISTORY_ALERTS:]:
            requests.delete(
                f"{base_url}/gatekeeper_alerts/history/{old_key}.json",
                params=params,
                timeout=timeout,
            )
        # Drop large chart payloads beyond the newest MAX_HISTORY_CHARTS entries
        for mid_key in keys[MAX_HISTORY_CHARTS:MAX_HISTORY_ALERTS]:
            requests.delete(
                f"{base_url}/gatekeeper_alerts/history/{mid_key}/chart_b64.json",
                params=params,
                timeout=timeout,
            )
    except Exception as exc:
        logger.debug("History prune skipped: %s", exc)


def lock_gatekeeper_now(
    reason: str = "MANUAL_LOCK_FROM_SERVER",
    firebase_db_url: Optional[str] = None,
    auth_token: Optional[str] = None,
    timeout: int = 8,
) -> Dict[str, Any]:
    """Immediately relock MT5 by setting `unlock_until` to 0."""
    return update_gatekeeper(
        signal=reason,
        window_seconds=0,
        firebase_db_url=firebase_db_url,
        auth_token=auth_token,
        timeout=timeout,
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    try:
        from dotenv import load_dotenv

        load_dotenv(".env")
    except ImportError:
        pass

    if len(sys.argv) >= 2 and sys.argv[1] == "--lock":
        result = lock_gatekeeper_now()
    else:
        sig = sys.argv[1] if len(sys.argv) >= 2 else "GREEN_FLIP"
        win = int(sys.argv[2]) if len(sys.argv) >= 3 else DEFAULT_WINDOW_SECONDS
        result = update_gatekeeper(signal=sig, window_seconds=win)

    print("Firebase response:", result)

"""Minimalist Streamlit dashboard for monitoring XAU/USD 15m VWEMA alerts."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from main import Config, run_check_cycle
from notifier import send_ntfy_alert, send_vma_alert_email
from state_store import load_state

st.set_page_config(
    page_title="XAU/USD 15m VMA Alerter",
    page_icon="📈",
    layout="centered",
)

config = Config.from_env()
state = load_state(config.state_file)

st.title("XAU/USD 15m VWEMA Alerter")
st.caption("Reads local state from the background scheduler (0 extra API calls on refresh).")

api_status = state.get("api_status", {})
connected = api_status.get("connected")
api_calls = int(state.get("api_calls_today", 0))
snapshot = state.get("latest_snapshot")

# Top status row
col1, col2 = st.columns(2)
with col1:
    if connected is True:
        st.success("API Status: Connected")
    elif connected is False:
        st.error(f"API Status: Error — {api_status.get('message', '')}")
    else:
        st.info("API Status: Waiting for first check")
    if api_status.get("last_checked_utc"):
        st.caption(f"Last checked (UTC): {api_status['last_checked_utc']}")

with col2:
    st.metric("Daily API Calls Used", f"{api_calls} / 800")
    st.progress(min(1.0, api_calls / 800.0))

st.divider()

# Current market & VMA metrics
if snapshot:
    m1, m2, m3 = st.columns(3)
    m1.metric("XAU/USD Close", f"${snapshot['close']:.2f}")
    m2.metric("VWEMA Value", f"{snapshot['vwema']:.4f}")

    color = snapshot.get("curr_color", "UNKNOWN")
    with m3:
        st.markdown("**VMA Color**")
        if color == "GREEN":
            st.markdown(
                "<div style='display:inline-block;padding:6px 14px;border-radius:8px;"
                "background:#16a34a;color:#fff;font-weight:700;font-size:16px;'>GREEN (BULL)</div>",
                unsafe_allow_html=True,
            )
        else:
            st.markdown(
                "<div style='display:inline-block;padding:6px 14px;border-radius:8px;"
                "background:#dc2626;color:#fff;font-weight:700;font-size:16px;'>RED (BEAR)</div>",
                unsafe_allow_html=True,
            )
    st.caption(f"Latest closed 15m candle (UTC): `{snapshot['candle_time']}`")
else:
    st.info("No candle snapshot yet. Start `main.py` or click **Fetch Live Now** below.")

st.divider()

# Action buttons
b1, b2 = st.columns(2)
with b1:
    if st.button("Send Test Email", use_container_width=True):
        try:
            if snapshot:
                send_vma_alert_email(
                    gmail_user=config.gmail_user,
                    gmail_app_password=config.gmail_app_password,
                    recipient_email=config.alert_recipient_email,
                    symbol=config.symbol,
                    timeframe="15m",
                    signal=snapshot.get("signal") or ("BULLISH" if snapshot["curr_color"] == "GREEN" else "BEARISH"),
                    curr_color=snapshot["curr_color"],
                    prev_color=snapshot["prev_color"],
                    close_price=snapshot["close"],
                    vwema_value=snapshot["vwema"],
                    candle_time=snapshot["candle_time"],
                    is_test=True,
                )
                if config.ntfy_topic:
                    send_ntfy_alert(
                        ntfy_topic=config.ntfy_topic,
                        ntfy_server=config.ntfy_server,
                        symbol=config.symbol,
                        timeframe="15m",
                        signal=snapshot.get("signal") or ("BULLISH" if snapshot["curr_color"] == "GREEN" else "BEARISH"),
                        curr_color=snapshot["curr_color"],
                        prev_color=snapshot["prev_color"],
                        close_price=snapshot["close"],
                        vwema_value=snapshot["vwema"],
                        candle_time=snapshot["candle_time"],
                        is_test=True,
                    )
            else:
                run_check_cycle(config, send_test_email=True)
            st.success(f"Test email sent to {config.alert_recipient_email}!")
        except Exception as exc:
            st.error(f"Test email failed: {exc}")

with b2:
    if st.button("Fetch Live Now (1 API Call)", use_container_width=True):
        try:
            run_check_cycle(config, send_test_email=False)
            st.rerun()
        except Exception as exc:
            st.error(f"Fetch failed: {exc}")

st.divider()

# Recent alerts log
st.subheader("Recent Color-Flip Alerts")
history = state.get("alert_history", [])
if history:
    df_hist = pd.DataFrame(history)
    cols = [
        c
        for c in ("candle_time", "signal", "prev_color", "curr_color", "close", "vwema", "email_sent")
        if c in df_hist.columns
    ]
    st.dataframe(df_hist[cols], use_container_width=True, hide_index=True)
else:
    st.caption("No VMA color-flip alerts recorded yet.")

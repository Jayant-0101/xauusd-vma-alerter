"""24/7 XAU/USD 5m VWEMA candle-close alerter."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
import os
import signal
import sys
import time
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

from chart import render_vma_chart
from indicator import evaluate_vma
from mt5_trader import (
    execute_vma_demo_trade,
    get_open_positions,
    is_in_ist_blackout,
    manage_open_positions,
    verify_demo_account,
)
from notifier import send_all_alerts
from state_store import append_alert, load_state, record_api_call, save_state
from twelvedata_client import (
    _parse_interval_minutes,
    _to_biquote_interval,
    fetch_candles_with_source,
)
from update_gatekeeper import DEFAULT_WINDOW_SECONDS, publish_signal_alert, update_gatekeeper

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("vma-alerter")

_RUNNING = True


def _handle_shutdown(signum: int, _frame: Any) -> None:
    global _RUNNING
    logger.info("Received signal %s, shutting down cleanly...", signum)
    _RUNNING = False


@dataclass(frozen=True)
class Config:
    twelvedata_api_key: str
    gmail_user: str
    gmail_app_password: str
    alert_recipient_email: str
    symbol: str = "XAU/USD"
    interval: str = "5min"
    outputsize: int = 500
    poll_delay_seconds: int = 1
    skip_weekends: bool = True
    state_file: str = "data/state.json"
    ntfy_topic: str = ""
    ntfy_server: str = "https://ntfy.sh"
    data_source: str = "auto"
    mt5_trading_enabled: bool = False
    metaapi_token: str = ""
    metaapi_account_id: str = ""
    metaapi_region: str = "new-york"
    mt5_symbol: str = "XAUUSD"
    mt5_max_loss_usd: float = 50.0
    mt5_breakeven_trigger_usd: float = 50.0
    mt5_be_lock_profit_usd: float = 5.0
    mt5_contract_size: float = 100.0
    mt5_account_leverage: int = 30
    mt5_margin_usage_cap: float = 90.0
    mt5_use_ist_blackout: bool = True
    firebase_db_url: str = ""
    firebase_auth_token: str = ""
    gatekeeper_window_seconds: int = DEFAULT_WINDOW_SECONDS

    @classmethod
    def from_env(cls) -> "Config":
        load_dotenv()
        return cls(
            twelvedata_api_key=os.getenv("TWELVEDATA_API_KEY", "").strip(),
            gmail_user=os.getenv("GMAIL_USER", "").strip(),
            gmail_app_password=os.getenv("GMAIL_APP_PASSWORD", "").strip(),
            alert_recipient_email=os.getenv("ALERT_RECIPIENT_EMAIL", "").strip(),
            symbol=os.getenv("SYMBOL", "XAU/USD").strip(),
            interval=os.getenv("INTERVAL", "5min").strip(),
            outputsize=int(os.getenv("OUTPUTSIZE", "500")),
            poll_delay_seconds=int(os.getenv("POLL_DELAY_SECONDS", "1")),
            skip_weekends=os.getenv("SKIP_WEEKENDS", "true").strip().lower() in ("1", "true", "yes"),
            state_file=os.getenv("STATE_FILE", "data/state.json").strip(),
            ntfy_topic=os.getenv("NTFY_TOPIC", "").strip(),
            ntfy_server=os.getenv("NTFY_SERVER", "https://ntfy.sh").strip(),
            data_source=os.getenv("DATA_SOURCE", "auto").strip().lower(),
            mt5_trading_enabled=(os.getenv("MT5_TRADING_ENABLED") or "false").strip().lower()
            in ("1", "true", "yes"),
            metaapi_token=os.getenv("METAAPI_TOKEN", "").strip(),
            metaapi_account_id=os.getenv("METAAPI_ACCOUNT_ID", "").strip(),
            metaapi_region=(os.getenv("METAAPI_REGION") or "new-york").strip().lower(),
            mt5_symbol=(os.getenv("MT5_SYMBOL") or "XAUUSD").strip(),
            mt5_max_loss_usd=float((os.getenv("MT5_MAX_LOSS_USD") or "50").strip()),
            mt5_breakeven_trigger_usd=float((os.getenv("MT5_BREAKEVEN_TRIGGER_USD") or "50").strip()),
            mt5_be_lock_profit_usd=float((os.getenv("MT5_BE_LOCK_PROFIT_USD") or "5").strip()),
            mt5_contract_size=float((os.getenv("MT5_CONTRACT_SIZE") or "100").strip()),
            mt5_account_leverage=int((os.getenv("MT5_ACCOUNT_LEVERAGE") or "30").strip()),
            mt5_margin_usage_cap=float((os.getenv("MT5_MARGIN_USAGE_CAP") or "90").strip()),
            mt5_use_ist_blackout=(os.getenv("MT5_USE_IST_BLACKOUT") or "true").strip().lower()
            in ("1", "true", "yes"),
            firebase_db_url=os.getenv("FIREBASE_DB_URL", "").strip(),
            firebase_auth_token=os.getenv("FIREBASE_AUTH_TOKEN", "").strip(),
            gatekeeper_window_seconds=int(
                (os.getenv("GATEKEEPER_WINDOW_SECONDS") or str(DEFAULT_WINDOW_SECONDS)).strip()
            ),
        )


_NY_TZ = ZoneInfo("America/New_York")


def is_gold_market_closed_utc(now_utc: datetime) -> bool:
    """Return True during NY weekend closure (Fri 17:15 - Sun 18:00 ET) or daily rollover (17:05 - 18:00 ET)."""
    et_now = now_utc.astimezone(_NY_TZ)
    wd = et_now.weekday()  # Mon=0 .. Sun=6
    hm = et_now.hour * 60 + et_now.minute
    if wd == 4 and hm >= 17 * 60 + 15:
        return True
    if wd == 5:
        return True
    if wd == 6 and hm < 18 * 60:
        return True
    # Daily NY rollover break (17:00-18:00 ET); allow 17:00-17:04 so the 16:55-17:00 bar close is fetched.
    if 17 * 60 + 5 <= hm < 18 * 60:
        return True
    return False


def next_candle_wake_utc(
    now_utc: datetime,
    interval_minutes: int = 5,
    delay_seconds: int = 1,
) -> datetime:
    """Compute the next candle-close boundary for interval_minutes plus delay_seconds."""
    total_minutes = now_utc.hour * 60 + now_utc.minute
    floored_total = (total_minutes // interval_minutes) * interval_minutes
    current_boundary = now_utc.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(
        minutes=floored_total
    )
    candidate = current_boundary + timedelta(seconds=delay_seconds)
    if now_utc < candidate:
        return candidate
    return current_boundary + timedelta(minutes=interval_minutes, seconds=delay_seconds)


def run_check_cycle(
    config: Config,
    send_test_email: bool = False,
    expected_latest_open: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Fetch closed candles, evaluate VWEMA, and send email if color flipped."""
    state = load_state(config.state_file)

    try:
        df, source_name = fetch_candles_with_source(
            api_key=config.twelvedata_api_key,
            symbol=config.symbol,
            interval=config.interval,
            outputsize=config.outputsize,
            data_source=config.data_source,
            expected_latest_open=expected_latest_open,
        )
        record_api_call(
            state,
            connected=True,
            message=f"OK ({source_name})",
            increment_counter=(source_name == "twelvedata"),
        )
    except Exception as exc:
        logger.error("Market data fetch failed: %s", exc)
        record_api_call(
            state,
            connected=False,
            message=str(exc),
            increment_counter=False,
        )
        save_state(config.state_file, state)
        raise

    result = evaluate_vma(df)
    result["data_source"] = source_name
    candle_time = result["candle_time"]
    curr_color = result["curr_color"]
    prev_color = result["prev_color"]
    close_price = result["close"]
    vwema_val = result["vwema"]
    signal_name = result["signal"]

    state["latest_snapshot"] = {
        "symbol": config.symbol,
        "interval": config.interval,
        "data_source": source_name,
        "candle_time": candle_time,
        "close": close_price,
        "vwema": vwema_val,
        "curr_color": curr_color,
        "prev_color": prev_color,
        "signal": signal_name,
        "updated_utc": datetime.now(timezone.utc).isoformat(),
    }

    logger.info(
        "%s %s [%s] | Closed: %s | Close: %.2f | VWEMA: %.4f | Color: %s (prev: %s) | TD calls today: %d/800",
        config.symbol,
        config.interval,
        source_name,
        candle_time,
        close_price,
        vwema_val,
        curr_color,
        prev_color,
        state["api_calls_today"],
    )

    if send_test_email:
        tf_label = _to_biquote_interval(config.interval)
        sig_label = signal_name or ("BULLISH" if curr_color == "GREEN" else "BEARISH")
        chart_png = render_vma_chart(
            df=result["df"],
            symbol=config.symbol,
            timeframe=tf_label,
            signal=signal_name,
            curr_color=curr_color,
            close_price=close_price,
            vwema_value=vwema_val,
            candle_time=candle_time,
            source_label=source_name,
        )
        results = send_all_alerts(
            gmail_user=config.gmail_user,
            gmail_app_password=config.gmail_app_password,
            recipient_email=config.alert_recipient_email,
            symbol=config.symbol,
            timeframe=tf_label,
            signal=sig_label,
            curr_color=curr_color,
            prev_color=prev_color,
            close_price=close_price,
            vwema_value=vwema_val,
            candle_time=candle_time,
            ntfy_topic=config.ntfy_topic,
            ntfy_server=config.ntfy_server,
            is_test=True,
            chart_png=chart_png,
        )
        email_ok, email_err = results.get("email", (False, "Not sent"))
        if not email_ok:
            raise RuntimeError(f"Test email failed: {email_err}")
        logger.info("Test email sent successfully to %s.", config.alert_recipient_email)
        if "ntfy" in results:
            ntfy_ok, ntfy_err = results["ntfy"]
            if ntfy_ok:
                logger.info("Test ntfy push sent to topic '%s'.", config.ntfy_topic)
            else:
                logger.error("Failed to send test ntfy push: %s", ntfy_err)
        save_state(config.state_file, state)
        return result

    mt5_trade_state = state.setdefault("mt5_trade_state", {})
    if config.mt5_trading_enabled and not send_test_email:
        try:
            in_blackout_now = config.mt5_use_ist_blackout and is_in_ist_blackout()
            mgmt = manage_open_positions(
                token=config.metaapi_token,
                account_id=config.metaapi_account_id,
                region=config.metaapi_region,
                mt5_symbol=config.mt5_symbol,
                close_price=close_price,
                trade_state=mt5_trade_state,
                be_trigger_usd=config.mt5_breakeven_trigger_usd,
                be_lock_profit_usd=config.mt5_be_lock_profit_usd,
                contract_size=config.mt5_contract_size,
                flip_signal=signal_name,
                in_blackout=in_blackout_now,
            )
            for item in mgmt.get("trailed", []):
                logger.info(
                    "MT5 DEMO BE lock (+$%.2f): position=%s SL -> %.2f (profit=$%.2f)",
                    config.mt5_be_lock_profit_usd,
                    item["position_id"],
                    item["new_sl"],
                    item["profit"],
                )
            for pos_id in mgmt.get("closed_by_sl", []):
                logger.info("MT5 DEMO close-confirmed SL closed position=%s", pos_id)
        except Exception as exc:
            logger.error("MT5 DEMO position management failed: %s", exc)

    if signal_name in ("BULLISH", "BEARISH"):
        if state.get("last_alerted_candle_time") == candle_time:
            logger.info("Duplicate candle %s already alerted; skipping email.", candle_time)
        else:
            logger.info("VMA flip detected (%s)! Rendering chart & sending alerts in parallel...", signal_name)
            if config.firebase_db_url and state.get("last_gatekeeper_candle_time") != candle_time:
                gk_signal = "GREEN_FLIP" if signal_name == "BULLISH" else "RED_FLIP"
                try:
                    update_gatekeeper(
                        signal=gk_signal,
                        window_seconds=config.gatekeeper_window_seconds,
                        firebase_db_url=config.firebase_db_url,
                        auth_token=config.firebase_auth_token,
                    )
                    state["last_gatekeeper_candle_time"] = candle_time
                except Exception as exc:
                    logger.error("Failed to update MT5 Gatekeeper: %s", exc)
            tf_label = _to_biquote_interval(config.interval)
            chart_png = render_vma_chart(
                df=result["df"],
                symbol=config.symbol,
                timeframe=tf_label,
                signal=signal_name,
                curr_color=curr_color,
                close_price=close_price,
                vwema_value=vwema_val,
                candle_time=candle_time,
                source_label=source_name,
            )
            if config.firebase_db_url:
                gk_signal = "GREEN_FLIP" if signal_name == "BULLISH" else "RED_FLIP"
                try:
                    publish_signal_alert(
                        signal=gk_signal,
                        symbol=config.symbol,
                        timeframe=tf_label,
                        curr_color=curr_color,
                        prev_color=prev_color,
                        close_price=close_price,
                        vwema_value=vwema_val,
                        candle_time=candle_time,
                        chart_png=chart_png,
                        window_seconds=config.gatekeeper_window_seconds,
                        is_test=False,
                        firebase_db_url=config.firebase_db_url,
                        auth_token=config.firebase_auth_token,
                    )
                except Exception as exc:
                    logger.error("Failed to publish Gatekeeper rich alert: %s", exc)
            results = send_all_alerts(
                gmail_user=config.gmail_user,
                gmail_app_password=config.gmail_app_password,
                recipient_email=config.alert_recipient_email,
                symbol=config.symbol,
                timeframe=tf_label,
                signal=signal_name,
                curr_color=curr_color,
                prev_color=prev_color,
                close_price=close_price,
                vwema_value=vwema_val,
                candle_time=candle_time,
                ntfy_topic=config.ntfy_topic,
                ntfy_server=config.ntfy_server,
                is_test=False,
                chart_png=chart_png,
            )
            email_ok, err_msg = results.get("email", (False, "Not sent"))
            if email_ok:
                state["last_alerted_candle_time"] = candle_time
                logger.info("Alert email sent to %s.", config.alert_recipient_email)
            else:
                logger.error("Failed to send alert email: %s", err_msg)

            if "ntfy" in results:
                ntfy_ok, ntfy_err = results["ntfy"]
                if ntfy_ok:
                    state["last_alerted_candle_time"] = candle_time
                    logger.info("ntfy push sent to topic '%s'.", config.ntfy_topic)
                else:
                    logger.error("Failed to send ntfy push: %s", ntfy_err)

            mt5_trade: Optional[Dict[str, Any]] = None
            if config.mt5_trading_enabled:
                try:
                    mt5_trade = execute_vma_demo_trade(
                        token=config.metaapi_token,
                        account_id=config.metaapi_account_id,
                        region=config.metaapi_region,
                        mt5_symbol=config.mt5_symbol,
                        signal=signal_name,
                        close_price=close_price,
                        candle_low=result["low"],
                        candle_high=result["high"],
                        trade_state=mt5_trade_state,
                        fixed_risk_usd=config.mt5_max_loss_usd,
                        account_leverage=config.mt5_account_leverage,
                        margin_usage_cap=config.mt5_margin_usage_cap,
                        contract_size=config.mt5_contract_size,
                        respect_ist_blackout=config.mt5_use_ist_blackout,
                    )
                    if mt5_trade.get("executed"):
                        logger.info(
                            "MT5 DEMO %s %s (%.2f lots) | CloseSL=%.2f | HardSL=%.2f | risk=$%.2f | orderId=%s",
                            mt5_trade.get("action"),
                            mt5_trade.get("symbol"),
                            mt5_trade.get("volume", 0.0),
                            mt5_trade.get("close_sl", 0.0),
                            mt5_trade.get("hard_sl", 0.0),
                            mt5_trade.get("risk_usd", 0.0),
                            mt5_trade.get("order_id"),
                        )
                    else:
                        logger.info("MT5 DEMO trade skipped: %s", mt5_trade.get("skipped_reason"))
                except Exception as exc:
                    mt5_trade = {"executed": False, "error": str(exc)}
                    logger.error("MT5 DEMO trade failed: %s", exc)

            append_alert(
                state,
                {
                    "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                    "candle_time": candle_time,
                    "signal": signal_name,
                    "prev_color": prev_color,
                    "curr_color": curr_color,
                    "close": close_price,
                    "vwema": vwema_val,
                    "email_sent": email_ok,
                    "error": err_msg,
                    "mt5_trade": mt5_trade,
                },
            )

    save_state(config.state_file, state)
    return result


def run_scheduler(config: Config) -> None:
    """Run 24/7 loop synced to configured candle closes (default 5-minute)."""
    signal.signal(signal.SIGINT, _handle_shutdown)
    signal.signal(signal.SIGTERM, _handle_shutdown)
    interval_minutes = _parse_interval_minutes(config.interval)

    logger.info(
        "Starting %s %s VWEMA alerter (delay=%ds, skip_weekends=%s)",
        config.symbol,
        config.interval,
        config.poll_delay_seconds,
        config.skip_weekends,
    )

    # Initial check on startup so state & dashboard populate immediately.
    now_utc = datetime.now(timezone.utc)
    if not (config.skip_weekends and is_gold_market_closed_utc(now_utc)):
        try:
            run_check_cycle(config)
        except Exception:
            pass
    else:
        logger.info("Gold market is closed for the weekend; waiting for Sunday open.")

    while _RUNNING:
        now_utc = datetime.now(timezone.utc)
        wake_utc = next_candle_wake_utc(
            now_utc,
            interval_minutes=interval_minutes,
            delay_seconds=config.poll_delay_seconds,
        )
        sleep_seconds = max(1.0, (wake_utc - now_utc).total_seconds())
        logger.info("Next check scheduled at %s UTC (in %.1fs)", wake_utc.strftime("%H:%M:%S"), sleep_seconds)

        # Sleep in short increments so SIGTERM/SIGINT exits promptly.
        end_time = time.monotonic() + sleep_seconds
        while _RUNNING and time.monotonic() < end_time:
            time.sleep(min(1.0, max(0.0, end_time - time.monotonic())))

        if not _RUNNING:
            break

        check_now = datetime.now(timezone.utc)
        if config.skip_weekends and is_gold_market_closed_utc(check_now):
            logger.info("Market closed (weekend / NY rollover) — skipping API call.")
            continue

        expected_latest_open = wake_utc.replace(second=0, microsecond=0) - timedelta(
            minutes=interval_minutes
        )
        try:
            run_check_cycle(config, expected_latest_open=expected_latest_open)
        except Exception:
            # Error already logged & recorded in state.json; continue running.
            pass


def replay_date_flip(config: Config, target_date: str) -> None:
    """Find the last VWEMA color flip on target_date (YYYY-MM-DD UTC) and send the real alert + chart."""
    df, source_name = fetch_candles_with_source(
        api_key=config.twelvedata_api_key,
        symbol=config.symbol,
        interval=config.interval,
        outputsize=max(config.outputsize, 500),
        data_source=config.data_source,
    )
    eval_res = evaluate_vma(df)
    data = eval_res["df"]
    date_mask = data["datetime"].dt.strftime("%Y-%m-%d") == target_date
    flip_mask = (data["vma_color"] != data["vma_color"].shift(1)) & (data.index > 0)
    flips = data[date_mask & flip_mask]
    if flips.empty and source_name != "twelvedata" and config.twelvedata_api_key:
        df, source_name = fetch_candles_with_source(
            api_key=config.twelvedata_api_key,
            symbol=config.symbol,
            interval=config.interval,
            outputsize=500,
            data_source="twelvedata",
        )
        eval_res = evaluate_vma(df)
        data = eval_res["df"]
        date_mask = data["datetime"].dt.strftime("%Y-%m-%d") == target_date
        flip_mask = (data["vma_color"] != data["vma_color"].shift(1)) & (data.index > 0)
        flips = data[date_mask & flip_mask]
    if flips.empty:
        raise RuntimeError(f"No VWEMA color flip found on {target_date} (UTC).")

    flip_idx = int(flips.index[-1])
    curr_row = data.iloc[flip_idx]
    prev_row = data.iloc[flip_idx - 1]
    curr_color = str(curr_row["vma_color"])
    prev_color = str(prev_row["vma_color"])
    signal_name = "BULLISH" if curr_color == "GREEN" else "BEARISH"
    close_price = float(curr_row["close"])
    vwema_val = float(curr_row["vwema"])
    candle_dt = curr_row["datetime"]
    candle_time = candle_dt.isoformat() if hasattr(candle_dt, "isoformat") else str(candle_dt)

    tf_label = _to_biquote_interval(config.interval)
    df_at_flip = data.iloc[: flip_idx + 1].copy()

    logger.info(
        "Replaying last flip on %s: %s (%s -> %s) @ %s | Close: %.2f | VWEMA: %.4f",
        target_date,
        signal_name,
        prev_color,
        curr_color,
        candle_time,
        close_price,
        vwema_val,
    )
    chart_png = render_vma_chart(
        df=df_at_flip,
        symbol=config.symbol,
        timeframe=tf_label,
        signal=signal_name,
        curr_color=curr_color,
        close_price=close_price,
        vwema_value=vwema_val,
        candle_time=candle_time,
        source_label=source_name,
    )
    results = send_all_alerts(
        gmail_user=config.gmail_user,
        gmail_app_password=config.gmail_app_password,
        recipient_email=config.alert_recipient_email,
        symbol=config.symbol,
        timeframe=tf_label,
        signal=signal_name,
        curr_color=curr_color,
        prev_color=prev_color,
        close_price=close_price,
        vwema_value=vwema_val,
        candle_time=candle_time,
        ntfy_topic=config.ntfy_topic,
        ntfy_server=config.ntfy_server,
        is_test=False,
        chart_png=chart_png,
    )
    email_ok, email_err = results.get("email", (False, "Not sent"))
    if email_ok:
        logger.info("Replay alert email sent to %s.", config.alert_recipient_email)
    else:
        logger.error("Failed to send replay alert email: %s", email_err)
    if "ntfy" in results:
        ntfy_ok, ntfy_err = results["ntfy"]
        if ntfy_ok:
            logger.info("Replay ntfy push sent to topic '%s'.", config.ntfy_topic)
        else:
            logger.error("Failed to send replay ntfy push: %s", ntfy_err)


def main() -> int:
    parser = argparse.ArgumentParser(description="XAU/USD 5m VWEMA Color-Flip Email Alerter")
    parser.add_argument(
        "--test-email",
        action="store_true",
        help="Test Twelve Data API connectivity and send a test Gmail alert, then exit.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single candle-close evaluation cycle and exit.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force --once execution even during weekend market closure.",
    )
    parser.add_argument(
        "--replay-date",
        type=str,
        default="",
        help="Replay the last color flip on YYYY-MM-DD (UTC) as a real alert with chart.",
    )
    parser.add_argument(
        "--test-mt5",
        action="store_true",
        help="Verify MetaApi MT5 DEMO account connectivity and open positions without placing a trade.",
    )
    args = parser.parse_args()

    config = Config.from_env()

    if args.test_mt5:
        info = verify_demo_account(
            token=config.metaapi_token,
            account_id=config.metaapi_account_id,
            region=config.metaapi_region,
        )
        positions = get_open_positions(
            token=config.metaapi_token,
            account_id=config.metaapi_account_id,
            region=config.metaapi_region,
            symbol=config.mt5_symbol,
        )
        logger.info(
            "MT5 DEMO connected: login=%s | server=%s | balance=%.2f %s | open %s positions=%d",
            info.get("login"),
            info.get("server"),
            float(info.get("balance", 0.0)),
            info.get("currency", ""),
            config.mt5_symbol,
            len(positions),
        )
        return 0

    if args.replay_date:
        replay_date_flip(config, args.replay_date.strip())
        return 0

    if args.test_email:
        run_check_cycle(config, send_test_email=True)
        return 0

    if args.once:
        now_utc = datetime.now(timezone.utc)
        if config.skip_weekends and not args.force and is_gold_market_closed_utc(now_utc):
            logger.info("Weekend market closure — skipping --once API call (use --force to override).")
            return 0
        run_check_cycle(config, send_test_email=False)
        return 0

    run_scheduler(config)
    return 0


if __name__ == "__main__":
    sys.exit(main())

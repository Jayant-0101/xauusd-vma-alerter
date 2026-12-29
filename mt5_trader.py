"""Demo-only MetaTrader 5 trade execution & risk management via MetaApi REST API."""

from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import requests
from requests.adapters import HTTPAdapter

_SESSION = requests.Session()
_SESSION.mount("https://", HTTPAdapter(pool_connections=2, pool_maxsize=2))

_SUCCESS_RETCODES = {"TRADE_RETCODE_DONE", "TRADE_RETCODE_DONE_PARTIAL", "TRADE_RETCODE_PLACED"}
_IST_TZ = ZoneInfo("Asia/Kolkata")


def is_in_ist_blackout(now_utc: Optional[datetime] = None) -> bool:
    """Return True during IST blackout windows: 00:00-02:30 IST and 03:30-08:00 IST."""
    ref = now_utc or datetime.now(timezone.utc)
    ist = ref.astimezone(_IST_TZ)
    hm = ist.hour * 60 + ist.minute
    in_block1 = (3 * 60 + 30) <= hm < (8 * 60)
    in_block2 = 0 <= hm < (2 * 60 + 30)
    return in_block1 or in_block2


def _base_url(region: str, account_id: str) -> str:
    clean_region = (region or "new-york").strip().lower()
    clean_id = (account_id or "").strip()
    if not clean_id:
        raise ValueError("METAAPI_ACCOUNT_ID is not configured.")
    return f"https://mt-client-api-v1.{clean_region}.agiliumtrade.ai/users/current/accounts/{clean_id}"


def _headers(token: str) -> Dict[str, str]:
    clean_token = (token or "").strip()
    if not clean_token:
        raise ValueError("METAAPI_TOKEN is not configured.")
    return {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "auth-token": clean_token,
    }


def _safe_json(resp: requests.Response) -> Any:
    """Raise HTTP errors with MetaApi message context and decode JSON safely."""
    try:
        data = resp.json()
    except ValueError:
        data = None

    if not resp.ok:
        detail = data.get("message") if isinstance(data, dict) else resp.text[:200]
        raise RuntimeError(f"MetaApi HTTP {resp.status_code}: {detail}")

    if data is None:
        raise RuntimeError("MetaApi returned invalid/empty JSON.")
    return data


def verify_demo_account(
    token: str,
    account_id: str,
    region: str = "new-york",
    timeout: int = 12,
) -> Dict[str, Any]:
    """Fetch MT5 account info and enforce that it is strictly a DEMO account."""
    url = f"{_base_url(region, account_id)}/account-information"
    resp = _SESSION.get(url, headers=_headers(token), timeout=timeout)
    info = _safe_json(resp)
    if not isinstance(info, dict):
        raise RuntimeError("MetaApi account-information returned unexpected payload.")

    account_type = info.get("type")
    if account_type != "ACCOUNT_TRADE_MODE_DEMO":
        raise RuntimeError(
            f"Refusing to trade: MT5 account is not a DEMO account (type={account_type!r})."
        )
    if info.get("tradeAllowed") is False:
        raise RuntimeError("MT5 demo account reports tradeAllowed=False.")
    return info


def get_open_positions(
    token: str,
    account_id: str,
    region: str = "new-york",
    symbol: Optional[str] = None,
    timeout: int = 12,
) -> List[Dict[str, Any]]:
    """Return currently open MT5 positions, optionally filtered by symbol."""
    url = f"{_base_url(region, account_id)}/positions"
    resp = _SESSION.get(url, headers=_headers(token), timeout=timeout)
    positions = _safe_json(resp)
    if not isinstance(positions, list):
        return []
    if symbol:
        target = symbol.strip().upper()
        return [p for p in positions if str(p.get("symbol", "")).upper() == target]
    return positions


def close_position(
    token: str,
    account_id: str,
    region: str,
    position_id: str,
    timeout: int = 12,
) -> Dict[str, Any]:
    """Close a single open MT5 position by ID."""
    url = f"{_base_url(region, account_id)}/trade"
    payload = {
        "actionType": "POSITION_CLOSE_ID",
        "positionId": str(position_id),
        "comment": "VWEMA 5m close",
    }
    resp = _SESSION.post(url, headers=_headers(token), json=payload, timeout=timeout)
    return _safe_json(resp)


def calculate_adaptive_trade_plan(
    signal: str,
    close_price: float,
    candle_low: float,
    candle_high: float,
    equity: float = 5000.0,
    use_fixed_risk: bool = True,
    fixed_risk_usd: float = 50.0,
    risk_percent: float = 1.0,
    account_leverage: int = 30,
    margin_usage_cap: float = 90.0,
    contract_size: float = 100.0,
    min_lot: float = 0.01,
    lot_step: float = 0.01,
) -> Dict[str, Any]:
    """Compute adaptive lot size, close-confirmed SL, and intrabar hard-cap SL matching Pine Script."""
    if signal not in ("BULLISH", "BEARISH"):
        raise ValueError(f"Unsupported trade signal: {signal!r}")
    if any(
        not math.isfinite(v) or v <= 0.0
        for v in (
            close_price,
            candle_low,
            candle_high,
            equity,
            fixed_risk_usd,
            risk_percent,
            margin_usage_cap,
            contract_size,
            min_lot,
            lot_step,
        )
    ):
        raise ValueError("Price, equity, risk, margin cap, lot, and contract parameters must be finite and > 0.")
    if account_leverage <= 0:
        raise ValueError("account_leverage must be > 0.")
    if candle_low > candle_high:
        raise ValueError(f"Invalid candle range: low ({candle_low}) > high ({candle_high}).")

    risk_usd = fixed_risk_usd if use_fixed_risk else (equity * risk_percent / 100.0)
    if signal == "BULLISH":
        close_sl = round(candle_low, 2)
        sl_dist = close_price - close_sl
    else:
        close_sl = round(candle_high, 2)
        sl_dist = close_sl - close_price

    raw_lots = (risk_usd / (sl_dist * contract_size)) if sl_dist > 0.0 else min_lot
    max_lots_by_margin = (equity * account_leverage * (margin_usage_cap / 100.0)) / (
        contract_size * close_price
    )
    capped_raw = min(raw_lots, max_lots_by_margin)
    floored_lots = math.floor((capped_raw / lot_step) + 1e-9) * lot_step
    lot_size = round(max(min_lot, floored_lots), 2)

    hard_offset = risk_usd / (lot_size * contract_size)
    hard_sl = round(close_price - hard_offset if signal == "BULLISH" else close_price + hard_offset, 2)

    return {
        "valid": True,
        "lot_size": lot_size,
        "close_sl": close_sl,
        "hard_sl": hard_sl,
        "risk_usd": round(risk_usd, 2),
    }


def manage_open_positions(
    token: str,
    account_id: str,
    region: str,
    mt5_symbol: str,
    close_price: float,
    trade_state: Dict[str, Any],
    use_break_even: bool = True,
    be_trigger_usd: float = 50.0,
    be_lock_profit_usd: float = 5.0,
    contract_size: float = 100.0,
    flip_signal: Optional[str] = None,
    in_blackout: bool = False,
    timeout: int = 12,
) -> Dict[str, Any]:
    """Manage break-even profit lock (+$5 at >=$50) and close-confirmed SL on open positions."""
    verify_demo_account(token=token, account_id=account_id, region=region, timeout=timeout)
    positions = get_open_positions(
        token=token,
        account_id=account_id,
        region=region,
        symbol=mt5_symbol,
        timeout=timeout,
    )

    trailed: List[Dict[str, Any]] = []
    closed: List[str] = []

    # If a reversal flip is about to close the opposite side (outside blackout), skip extra modify/close here.
    skip_pos_type: Optional[str] = None
    if not in_blackout:
        if flip_signal == "BULLISH":
            skip_pos_type = "POSITION_TYPE_SELL"
        elif flip_signal == "BEARISH":
            skip_pos_type = "POSITION_TYPE_BUY"

    for pos in positions:
        pos_id = str(pos.get("id", ""))
        pos_type = pos.get("type")
        if not pos_id or pos_type not in ("POSITION_TYPE_BUY", "POSITION_TYPE_SELL"):
            continue
        if pos_type == skip_pos_type:
            continue

        open_price = float(pos.get("openPrice") or 0.0)
        lots = float(pos.get("volume") or 0.0)
        curr_sl = float(pos.get("stopLoss") or 0.0)
        profit = float(
            pos.get("unrealizedProfit")
            if pos.get("unrealizedProfit") is not None
            else (pos.get("profit") or 0.0)
        )

        # 1. Break-even + profit lock ($50 trigger -> lock +$5 profit)
        if use_break_even and profit >= be_trigger_usd and open_price > 0.0 and lots > 0.0:
            lock_offset = be_lock_profit_usd / (lots * contract_size)
            if pos_type == "POSITION_TYPE_BUY":
                locked_price = round(open_price + lock_offset, 2)
                if curr_sl < locked_price - 1e-5:
                    url = f"{_base_url(region, account_id)}/trade"
                    resp = _SESSION.post(
                        url,
                        headers=_headers(token),
                        json={"actionType": "POSITION_MODIFY", "positionId": pos_id, "stopLoss": locked_price},
                        timeout=timeout,
                    )
                    _safe_json(resp)
                    trade_state["long_sl"] = locked_price
                    trailed.append({"position_id": pos_id, "new_sl": locked_price, "profit": round(profit, 2)})
            else:
                locked_price = round(open_price - lock_offset, 2)
                if curr_sl == 0.0 or curr_sl > locked_price + 1e-5:
                    url = f"{_base_url(region, account_id)}/trade"
                    resp = _SESSION.post(
                        url,
                        headers=_headers(token),
                        json={"actionType": "POSITION_MODIFY", "positionId": pos_id, "stopLoss": locked_price},
                        timeout=timeout,
                    )
                    _safe_json(resp)
                    trade_state["short_sl"] = locked_price
                    trailed.append({"position_id": pos_id, "new_sl": locked_price, "profit": round(profit, 2)})

        # 2. Close-confirmed SL on closed 5m candle
        if pos_type == "POSITION_TYPE_BUY":
            long_sl = trade_state.get("long_sl")
            if long_sl is not None and close_price < float(long_sl):
                close_position(token=token, account_id=account_id, region=region, position_id=pos_id, timeout=timeout)
                closed.append(pos_id)
        else:
            short_sl = trade_state.get("short_sl")
            if short_sl is not None and close_price > float(short_sl):
                close_position(token=token, account_id=account_id, region=region, position_id=pos_id, timeout=timeout)
                closed.append(pos_id)

    return {"trailed": trailed, "closed_by_sl": closed}


def execute_vma_demo_trade(
    token: str,
    account_id: str,
    region: str,
    mt5_symbol: str,
    signal: str,
    close_price: float,
    candle_low: float,
    candle_high: float,
    trade_state: Dict[str, Any],
    use_fixed_risk: bool = True,
    fixed_risk_usd: float = 50.0,
    risk_percent: float = 1.0,
    account_leverage: int = 30,
    margin_usage_cap: float = 90.0,
    contract_size: float = 100.0,
    respect_ist_blackout: bool = True,
    now_utc: Optional[datetime] = None,
    timeout: int = 15,
) -> Dict[str, Any]:
    """Execute Pine Script reversal entry on flip (respecting IST blackout windows)."""
    if respect_ist_blackout and is_in_ist_blackout(now_utc):
        return {"executed": False, "skipped_reason": "IST blackout window active (00:00-02:30 or 03:30-08:00 IST)"}

    info = verify_demo_account(token=token, account_id=account_id, region=region, timeout=timeout)
    equity = float(info.get("equity") or info.get("balance") or 5000.0)
    positions = get_open_positions(
        token=token,
        account_id=account_id,
        region=region,
        symbol=mt5_symbol,
        timeout=timeout,
    )

    desired_pos_type = "POSITION_TYPE_BUY" if signal == "BULLISH" else "POSITION_TYPE_SELL"
    opposite_pos_type = "POSITION_TYPE_SELL" if signal == "BULLISH" else "POSITION_TYPE_BUY"
    action_type = "ORDER_TYPE_BUY" if signal == "BULLISH" else "ORDER_TYPE_SELL"

    closed_ids: List[str] = []
    same_direction_open = False

    for pos in positions:
        pos_type = pos.get("type")
        pos_id = str(pos.get("id", ""))
        if pos_type == opposite_pos_type and pos_id:
            close_position(
                token=token,
                account_id=account_id,
                region=region,
                position_id=pos_id,
                timeout=timeout,
            )
            closed_ids.append(pos_id)
        elif pos_type == desired_pos_type:
            same_direction_open = True

    plan = calculate_adaptive_trade_plan(
        signal=signal,
        close_price=close_price,
        candle_low=candle_low,
        candle_high=candle_high,
        equity=equity,
        use_fixed_risk=use_fixed_risk,
        fixed_risk_usd=fixed_risk_usd,
        risk_percent=risk_percent,
        account_leverage=account_leverage,
        margin_usage_cap=margin_usage_cap,
        contract_size=contract_size,
    )

    if signal == "BULLISH":
        trade_state["long_sl"] = plan["close_sl"]
    else:
        trade_state["short_sl"] = plan["close_sl"]

    if same_direction_open:
        return {
            "executed": False,
            "skipped_reason": f"Already holding {desired_pos_type} on {mt5_symbol}",
            "closed_positions": closed_ids,
            "account_login": info.get("login"),
            "balance": info.get("balance"),
        }

    order_payload: Dict[str, Any] = {
        "actionType": action_type,
        "symbol": mt5_symbol.strip(),
        "volume": plan["lot_size"],
        "stopLoss": plan["hard_sl"],
        "stopLossUnits": "ABSOLUTE_PRICE",
        "comment": "VWEMA 5m",
    }

    url = f"{_base_url(region, account_id)}/trade"
    resp = _SESSION.post(url, headers=_headers(token), json=order_payload, timeout=timeout)
    result = _safe_json(resp)

    string_code = str(result.get("stringCode", ""))
    numeric_code = result.get("numericCode")
    if string_code and string_code not in _SUCCESS_RETCODES and numeric_code != 10009:
        raise RuntimeError(
            f"MT5 demo order rejected ({string_code} / {numeric_code}): {result.get('message', '')}"
        )

    return {
        "executed": True,
        "action": action_type,
        "symbol": mt5_symbol.strip(),
        "volume": plan["lot_size"],
        "close_sl": plan["close_sl"],
        "hard_sl": plan["hard_sl"],
        "risk_usd": plan["risk_usd"],
        "order_id": result.get("orderId"),
        "position_id": result.get("positionId"),
        "closed_positions": closed_ids,
        "account_login": info.get("login"),
        "balance": info.get("balance"),
        "string_code": string_code,
    }

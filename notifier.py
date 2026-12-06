"""Gmail SMTP and ntfy.sh push alert senders."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
import smtplib
from typing import Dict, Optional, Tuple

import requests
from requests.adapters import HTTPAdapter

_NTFY_SESSION = requests.Session()
_NTFY_SESSION.mount("https://", HTTPAdapter(pool_connections=4, pool_maxsize=4))
_NTFY_SESSION.mount("http://", HTTPAdapter(pool_connections=4, pool_maxsize=4))


def send_vma_alert_email(
    gmail_user: str,
    gmail_app_password: str,
    recipient_email: str,
    symbol: str,
    timeframe: str,
    signal: str,
    curr_color: str,
    prev_color: str,
    close_price: float,
    vwema_value: float,
    candle_time: str,
    is_test: bool = False,
    timeout: int = 10,
    chart_png: Optional[bytes] = None,
) -> None:
    """Send a formatted HTML + plain-text alert email via Gmail SMTP_SSL (port 465)."""
    if not gmail_user or "your_email" in gmail_user:
        raise ValueError("GMAIL_USER is not configured in .env.")
    if not gmail_app_password or "your_16_char" in gmail_app_password:
        raise ValueError("GMAIL_APP_PASSWORD is not configured in .env.")
    if not recipient_email or "recipient_email" in recipient_email:
        raise ValueError("ALERT_RECIPIENT_EMAIL is not configured in .env.")

    if is_test:
        subject = f"[TEST] {symbol} {timeframe} VMA Alert Connection Check ({curr_color})"
        headline = f"TEST ALERT — {symbol} ({timeframe})"
        accent = "#2563eb"
    elif signal == "BULLISH":
        subject = f"BULLISH: {symbol} {timeframe} VMA Turned GREEN @ {close_price:.2f}"
        headline = "BULLISH — VMA Turned GREEN"
        accent = "#16a34a"
    else:
        subject = f"BEARISH: {symbol} {timeframe} VMA Turned RED @ {close_price:.2f}"
        headline = "BEARISH — VMA Turned RED"
        accent = "#dc2626"

    plain_body = (
        f"{headline}\n"
        f"{'-' * len(headline)}\n"
        f"Symbol:          {symbol}\n"
        f"Timeframe:       {timeframe}\n"
        f"New VMA Color:   {curr_color} (Previous: {prev_color})\n"
        f"Close Price:     {close_price:.2f}\n"
        f"VMA Value:       {vwema_value:.4f}\n"
        f"Candle Time:     {candle_time}\n"
    )

    chart_html = (
        '<div style="margin-top: 14px;">'
        '<img src="cid:vma_chart" alt="VMA Chart" style="width: 100%; border-radius: 8px; display: block;" />'
        "</div>"
        if chart_png
        else ""
    )

    html_body = f"""
    <html>
      <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; color: #111827; padding: 16px;">
        <div style="max-width: 640px; border: 1px solid #e5e7eb; border-radius: 10px; overflow: hidden;">
          <div style="background: {accent}; color: #ffffff; padding: 14px 18px; font-size: 16px; font-weight: 700;">
            {headline}
          </div>
          <div style="padding: 16px 18px;">
            <table style="width: 100%; border-collapse: collapse; font-size: 14px;">
              <tr><td style="padding: 6px 0; color: #6b7280;">Symbol</td><td style="padding: 6px 0; font-weight: 600;">{symbol}</td></tr>
              <tr><td style="padding: 6px 0; color: #6b7280;">Timeframe</td><td style="padding: 6px 0; font-weight: 600;">{timeframe}</td></tr>
              <tr><td style="padding: 6px 0; color: #6b7280;">New VMA Color</td><td style="padding: 6px 0; font-weight: 700; color: {accent};">{curr_color} (was {prev_color})</td></tr>
              <tr><td style="padding: 6px 0; color: #6b7280;">Close Price</td><td style="padding: 6px 0; font-weight: 600;">{close_price:.2f}</td></tr>
              <tr><td style="padding: 6px 0; color: #6b7280;">VMA Value</td><td style="padding: 6px 0; font-weight: 600;">{vwema_value:.4f}</td></tr>
              <tr><td style="padding: 6px 0; color: #6b7280;">Candle Timestamp</td><td style="padding: 6px 0;">{candle_time}</td></tr>
            </table>
            {chart_html}
          </div>
        </div>
      </body>
    </html>
    """

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = gmail_user
    msg["To"] = recipient_email
    msg.set_content(plain_body)
    msg.add_alternative(html_body, subtype="html")
    if chart_png:
        msg.get_payload()[1].add_related(
            chart_png,
            maintype="image",
            subtype="png",
            cid="<vma_chart>",
            filename="vma_chart.png",
        )

    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=timeout) as server:
        server.login(gmail_user, gmail_app_password)
        server.send_message(msg)



def send_ntfy_alert(
    ntfy_topic: str,
    symbol: str,
    timeframe: str,
    signal: str,
    curr_color: str,
    prev_color: str,
    close_price: float,
    vwema_value: float,
    candle_time: str,
    ntfy_server: str = "https://ntfy.sh",
    is_test: bool = False,
    timeout: int = 6,
    chart_png: Optional[bytes] = None,
) -> None:
    """Send an instant push notification via ntfy.sh (no SIM or account required)."""
    topic = ntfy_topic.strip()
    if not topic:
        return

    server = ntfy_server.rstrip("/")
    url = f"{server}/{topic}"

    if is_test:
        title = f"[TEST] {symbol} {timeframe} VMA ({curr_color})"
        tags = "white_check_mark"
    elif signal == "BULLISH":
        title = f"BULLISH: {symbol} {timeframe} VMA Turned GREEN"
        tags = "chart_with_upwards_trend,green_circle"
    else:
        title = f"BEARISH: {symbol} {timeframe} VMA Turned RED"
        tags = "chart_with_downwards_trend,red_circle"

    if chart_png:
        summary_line = (
            f"Color: {prev_color} -> {curr_color} | "
            f"Close: {close_price:.2f} | VWEMA: {vwema_value:.4f} | {candle_time}"
        )
        resp = _NTFY_SESSION.post(
            url,
            data=chart_png,
            headers={
                "Title": title,
                "Message": summary_line,
                "Filename": "vma_chart.png",
                "Priority": "high",
                "Tags": tags,
            },
            timeout=timeout,
        )
    else:
        body = (
            f"Color: {prev_color} -> {curr_color}\n"
            f"Close: {close_price:.2f} | VWEMA: {vwema_value:.4f}\n"
            f"Candle: {candle_time}"
        )
        resp = _NTFY_SESSION.post(
            url,
            data=body.encode("utf-8"),
            headers={
                "Title": title,
                "Priority": "high",
                "Tags": tags,
            },
            timeout=timeout,
        )
    resp.raise_for_status()


def send_all_alerts(
    gmail_user: str,
    gmail_app_password: str,
    recipient_email: str,
    symbol: str,
    timeframe: str,
    signal: str,
    curr_color: str,
    prev_color: str,
    close_price: float,
    vwema_value: float,
    candle_time: str,
    ntfy_topic: str = "",
    ntfy_server: str = "https://ntfy.sh",
    is_test: bool = False,
    chart_png: Optional[bytes] = None,
) -> Dict[str, Tuple[bool, str]]:
    """Dispatch Gmail SMTP and ntfy.sh alerts concurrently for lowest latency."""
    results: Dict[str, Tuple[bool, str]] = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {
            "email": pool.submit(
                send_vma_alert_email,
                gmail_user=gmail_user,
                gmail_app_password=gmail_app_password,
                recipient_email=recipient_email,
                symbol=symbol,
                timeframe=timeframe,
                signal=signal,
                curr_color=curr_color,
                prev_color=prev_color,
                close_price=close_price,
                vwema_value=vwema_value,
                candle_time=candle_time,
                is_test=is_test,
                chart_png=chart_png,
            )
        }
        if ntfy_topic and ntfy_topic.strip():
            futures["ntfy"] = pool.submit(
                send_ntfy_alert,
                ntfy_topic=ntfy_topic,
                symbol=symbol,
                timeframe=timeframe,
                signal=signal,
                curr_color=curr_color,
                prev_color=prev_color,
                close_price=close_price,
                vwema_value=vwema_value,
                candle_time=candle_time,
                ntfy_server=ntfy_server,
                is_test=is_test,
                chart_png=chart_png,
            )

        for channel, fut in futures.items():
            try:
                fut.result()
                results[channel] = (True, "")
            except Exception as exc:
                results[channel] = (False, str(exc))

    return results

# XAU/USD 15m VWEMA Color-Flip Email Alerter

A lightweight, free-to-run Python application that monitors **XAU/USD (Gold) 15-minute candlesticks** via Twelve Data's free REST API, computes the **VWEMA (Variable Moving Average)** line, and sends an instant **Gmail** alert whenever the line flips **Red → Green** (Bullish) or **Green → Red** (Bearish).

## How It Minimizes API Calls
- **Candle-Close Sync**: Polls only at `:00`, `:15`, `:30`, and `:45` (+4 seconds) UTC — at most **96 API calls/day** out of Twelve Data's **800/day** free tier.
- **Weekend Skip (`SKIP_WEEKENDS=true`)**: Skips polling when Gold is closed (Fri 22:15 UTC – Sun 21:45 UTC), bringing average usage down to **~68 calls/day**.
- **Zero-API Dashboard**: `app.py` reads from `data/state.json` written by `main.py`, so refreshing the dashboard uses **0 extra API calls**.
- **Confirmed Closed Bars Only**: Drops any currently forming bar (`now_utc < bar_open + 15m`) and tracks `last_alerted_candle_time` so duplicate emails are never sent.

---

## 1. Configure `.env`

1. Copy `.env.example` to `.env` (already created for you with your Twelve Data API key).
2. Create a **Gmail App Password** (Gmail does not allow regular account passwords for SMTP):
   - Enable **2-Step Verification** on your Google Account.
   - Go to **Google Account → Security → App Passwords** (or search "App Passwords").
   - Generate a 16-character password for "Mail".
3. Fill in `.env`:
   ```env
   TWELVEDATA_API_KEY=your_twelvedata_api_key
   GMAIL_USER=your_email@gmail.com
   GMAIL_APP_PASSWORD=xxxx xxxx xxxx xxxx
   ALERT_RECIPIENT_EMAIL=recipient@gmail.com
   ```

---

## 2. Run Locally (Python)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### Test Twelve Data + Gmail SMTP
```bash
python main.py --test-email
```

### Run 24/7 Alerter
```bash
python main.py
```

### Run Optional Streamlit Dashboard (separate terminal)
```bash
streamlit run app.py
```
Open `http://localhost:8501` in your browser.

---

## 3. Run 24/7 with Docker (Recommended)

Run both the 24/7 alerter and the dashboard:
```bash
docker compose up -d --build
```
- View logs: `docker compose logs -f alerter`
- Dashboard: `http://localhost:8501`
- Stop: `docker compose down`

To run **only** the lightweight alerter (no dashboard):
```bash
docker compose up -d --build alerter
```

### Free 24/7 Cloud Hosting Options
Because this app uses minimal RAM (~60 MB for `main.py` alone) and no database server, you can deploy the Docker container for free on:
- **Oracle Cloud Always Free VM** (Ubuntu ARM/AMD instance + `docker compose up -d`)
- **Fly.io / Railway / Render** (deploy `Dockerfile` as a background worker)
- Any **Raspberry Pi** or home server running Docker.

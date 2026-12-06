#!/usr/bin/env bash
set -euo pipefail

# One-command setup for Ubuntu/Debian VMs (e.g. Google Cloud Always Free e2-micro).
# Installs dependencies, configures .env, tests alerts, and registers a 24/7 systemd service.

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_DIR"

echo "==> [1/5] Installing system packages (git, python3-venv, python3-pip)..."
sudo apt-get update -qq
sudo apt-get install -y -qq git python3-venv python3-pip

echo "==> [2/5] Creating Python virtual environment and installing dependencies..."
python3 -m venv .venv
.venv/bin/pip install --upgrade pip -q
.venv/bin/pip install -q requests pandas numpy python-dotenv matplotlib

echo "==> [3/5] Configuring .env..."
if [ -f .env ]; then
  echo "    Existing .env found — keeping current configuration."
else
  read -r -p "Twelve Data API key: " TD_KEY
  read -r -p "Gmail address (sender): " GMAIL_USER
  read -r -s -p "Gmail 16-char App Password: " GMAIL_PASS
  echo ""
  read -r -p "Alert recipient email [$GMAIL_USER]: " RECIPIENT_EMAIL
  RECIPIENT_EMAIL="${RECIPIENT_EMAIL:-$GMAIL_USER}"
  read -r -p "ntfy.sh topic (leave blank to disable): " NTFY_TOPIC

  cat > .env <<EOF
TWELVEDATA_API_KEY=${TD_KEY}
GMAIL_USER=${GMAIL_USER}
GMAIL_APP_PASSWORD=${GMAIL_PASS}
ALERT_RECIPIENT_EMAIL=${RECIPIENT_EMAIL}
NTFY_TOPIC=${NTFY_TOPIC}
NTFY_SERVER=https://ntfy.sh
SYMBOL=XAU/USD
INTERVAL=15min
OUTPUTSIZE=100
POLL_DELAY_SECONDS=1
SKIP_WEEKENDS=true
STATE_FILE=data/state.json
EOF
  chmod 600 .env
  echo "    Saved .env (permissions 600)."
fi

echo "==> [4/5] Sending test email/push with chart image..."
.venv/bin/python main.py --test-email

echo "==> [5/5] Registering 24/7 systemd service (vma-alerter)..."
SERVICE_USER="$(whoami)"
sudo tee /etc/systemd/system/vma-alerter.service > /dev/null <<EOF
[Unit]
Description=XAU/USD 15m VWEMA Alerter
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${SERVICE_USER}
WorkingDirectory=${REPO_DIR}
ExecStart=${REPO_DIR}/.venv/bin/python main.py
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now vma-alerter

echo ""
echo "Done! vma-alerter is now running 24/7."
echo "View live logs: sudo journalctl -u vma-alerter -f"

#!/bin/bash
# install.sh — run as trader user after cloning the repo.
# Sets up the venv, installs requirements, initialises the DB.
# Safe to re-run (idempotent).

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
APP_DIR="$REPO_ROOT/trading_system"
VENV="$APP_DIR/.venv"

echo "=== UncleJV2 installer ==="
echo "App dir : $APP_DIR"
echo "Venv    : $VENV"
echo ""

if [ ! -f "$APP_DIR/.env" ]; then
  echo "ERROR: $APP_DIR/.env not found."
  echo "  cp $APP_DIR/.env.example $APP_DIR/.env"
  echo "  then edit it with your real keys before continuing."
  exit 1
fi

echo "=== [1/5] Python venv ==="
if [ ! -d "$VENV" ]; then
  python3 -m venv "$VENV"
  echo "Venv created."
else
  echo "Venv already exists."
fi

echo "=== [2/5] pip install ==="
# --no-cache-dir saves ~200 MB on the small boot disk
"$VENV/bin/pip" install --upgrade pip --quiet
"$VENV/bin/pip" install \
  --no-cache-dir \
  --quiet \
  -r "$APP_DIR/requirements.txt"
echo "Requirements installed."

echo "=== [3/5] Initialise DB ==="
cd "$APP_DIR"
"$VENV/bin/python" -c "
from db.models import init_db
init_db()
print('  DB initialised at', __import__('db.models', fromlist=['DB_PATH']).DB_PATH)
"

echo "=== [4/5] Verify Alpaca connection ==="
cd "$APP_DIR"
"$VENV/bin/python" -c "
import os; os.chdir('$APP_DIR')
from dotenv import load_dotenv; load_dotenv()
from brokers.alpaca_client import AlpacaClient
client = AlpacaClient(paper=True)
acct = client.get_account()
print(f'  Alpaca OK — equity \${float(acct.equity):,.2f}')
"

echo "=== [5/5] Install systemd services and crontab ==="
DEPLOY_DIR="$APP_DIR/deploy"

# Systemd services
sudo cp "$DEPLOY_DIR/market-monitor.service" /etc/systemd/system/
sudo cp "$DEPLOY_DIR/streamlit.service"      /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable streamlit
echo "  Systemd units installed."

# Crontab for trader user
# Replace placeholder with real app dir path then install
sed "s|/opt/trading/trading_system|$APP_DIR|g" "$DEPLOY_DIR/crontab.txt" | crontab -
echo "  Crontab installed."

echo ""
echo "======================================================"
echo "  install.sh complete."
echo ""
echo "  Recommended first run (dry-run to verify):"
echo "    cd $APP_DIR"
echo "    source .venv/bin/activate"
echo "    python -m data.ingest          # ~3 min, first time"
echo "    python -m systems.regime"
echo "    python -m systems.screener"
echo "    python -m orchestrator.nightly # runs all three"
echo "    python -m orchestrator.market_open  # dry-run by default"
echo ""
echo "  Start dashboard:"
echo "    sudo systemctl start streamlit"
echo "    # then SSH tunnel: ssh -L 8501:localhost:8501 trader@VM_IP"
echo "======================================================"

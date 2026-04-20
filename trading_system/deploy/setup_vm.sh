#!/bin/bash
# setup_vm.sh — run ONCE as root on a fresh Debian 12 e2-micro VM.
# Creates the trader user, installs system deps, sets up directories and logs.
# Does NOT clone the repo — do that manually after running this script.

set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "ERROR: run as root (sudo bash setup_vm.sh)" >&2
  exit 1
fi

echo "=== [1/7] System update ==="
apt-get update -qq
apt-get upgrade -y -qq

echo "=== [2/7] System packages ==="
apt-get install -y -qq \
  python3 python3-pip python3-venv python3-dev \
  sqlite3 \
  git curl wget \
  build-essential \
  tzdata \
  logrotate

# Set timezone to ET so cron TZ overrides are consistent
timedatectl set-timezone America/New_York
echo "Timezone: $(timedatectl show -p Timezone --value)"

echo "=== [3/7] Swap file (2 GB) ==="
# e2-micro has 1 GB RAM — swap prevents OOM during pip install and ingest
if [ ! -f /swapfile ]; then
  fallocate -l 2G /swapfile
  chmod 600 /swapfile
  mkswap /swapfile
  swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
  echo "Swap created and enabled."
else
  echo "Swap already exists, skipping."
fi

echo "=== [4/7] trader user ==="
if ! id trader &>/dev/null; then
  useradd -m -s /bin/bash -c "Trading system service account" trader
  echo "User 'trader' created."
else
  echo "User 'trader' already exists."
fi

echo "=== [5/7] Directory structure ==="
mkdir -p /opt/trading
mkdir -p /var/log/trading
chown -R trader:trader /opt/trading
chown -R trader:trader /var/log/trading
chmod 750 /opt/trading
chmod 750 /var/log/trading

# Give trader access to start/stop the systemd services
# (via sudo, no password required for specific commands)
cat > /etc/sudoers.d/trader-systemd << 'EOF'
trader ALL=(root) NOPASSWD: /bin/systemctl start market-monitor
trader ALL=(root) NOPASSWD: /bin/systemctl stop market-monitor
trader ALL=(root) NOPASSWD: /bin/systemctl restart streamlit
trader ALL=(root) NOPASSWD: /bin/systemctl status market-monitor
trader ALL=(root) NOPASSWD: /bin/systemctl status streamlit
EOF
chmod 440 /etc/sudoers.d/trader-systemd

echo "=== [6/7] Log rotation ==="
cat > /etc/logrotate.d/trading << 'EOF'
/var/log/trading/*.log {
    daily
    rotate 14
    compress
    missingok
    notifempty
    copytruncate
}
EOF

echo "=== [7/7] Kill switch directory ==="
# /var/lock is world-writable by default; just confirm it exists
ls /var/lock > /dev/null
echo "Kill switch path: /var/lock/trading_halt  (touch to halt, rm to resume)"

echo ""
echo "======================================================"
echo "  setup_vm.sh complete."
echo ""
echo "  Next steps:"
echo "    1. Switch to trader user:  su - trader"
echo "    2. Set up SSH key for GitHub:"
echo "       ssh-keygen -t ed25519 -C 'trader@trading-vm'"
echo "       cat ~/.ssh/id_ed25519.pub  # add to GitHub repo as deploy key"
echo "    3. Clone the repo:"
echo "       git clone git@github.com:YOUR_USER/UncleJV2.git /opt/trading"
echo "    4. Run install.sh:"
echo "       bash /opt/trading/trading_system/deploy/install.sh"
echo "======================================================"

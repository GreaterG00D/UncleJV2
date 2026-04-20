# Deploy Guide — UncleJV2 on GCP e2-micro

All trading runs in **DRY_RUN=true** until you explicitly flip the flag after
the mandatory 30-day paper period.

---

## Prerequisites

- Google Cloud account with billing enabled (e2-micro is free-tier eligible)
- GitHub repo with this code (private recommended)
- Alpaca paper API keys
- Telegram bot token + chat ID (optional but recommended)

---

## Step 1 — Create the GCP VM

### Option A: gcloud CLI (recommended)

```bash
# Install gcloud if needed: https://cloud.google.com/sdk/docs/install
gcloud auth login
gcloud projects create unclejv2-trading --name="UncleJV2 Trading"
gcloud config set project unclejv2-trading

# Enable Compute Engine
gcloud services enable compute.googleapis.com

# Create VM (e2-micro, us-central1-a, Debian 12, 30 GB disk)
gcloud compute instances create trading-vm \
  --machine-type=e2-micro \
  --zone=us-central1-a \
  --image-family=debian-12 \
  --image-project=debian-cloud \
  --boot-disk-size=30GB \
  --boot-disk-type=pd-standard \
  --scopes=default \
  --no-address   # no external IP needed if you SSH via IAP

# If you want a persistent external IP instead:
# gcloud compute addresses create trading-vm-ip --region=us-central1
# gcloud compute instances add-access-config trading-vm --address=STATIC_IP
```

### Option B: GCP Console

1. Console → Compute Engine → VM Instances → Create Instance
2. Name: `trading-vm` | Region: `us-central1` | Zone: `us-central1-a`
3. Machine type: **e2-micro** (General purpose → E2)
4. Boot disk: Debian 12 (Bookworm), 30 GB Standard persistent disk
5. Identity and API access: defaults are fine
6. Firewall: leave both HTTP/HTTPS **unchecked** (dashboard is SSH-tunnelled only)
7. Click Create

---

## Step 2 — SSH into the VM

```bash
# Via IAP tunnel (no external IP required):
gcloud compute ssh trading-vm --zone=us-central1-a --tunnel-through-iap

# Or with external IP:
ssh -i ~/.ssh/your_key user@EXTERNAL_IP
```

---

## Step 3 — Run setup_vm.sh

This installs system packages, creates the `trader` user, sets up swap,
and creates directory structure. Run as root:

```bash
# On the VM:
sudo -i
curl -fsSL https://raw.githubusercontent.com/YOUR_USER/UncleJV2/main/trading_system/deploy/setup_vm.sh \
  | bash

# Or if you've already cloned:
sudo bash /path/to/trading_system/deploy/setup_vm.sh
```

Expected output ends with:
```
Kill switch path: /var/lock/trading_halt  (touch to halt, rm to resume)
setup_vm.sh complete.
```

---

## Step 4 — Set up SSH key and clone the repo

```bash
# Switch to trader user
sudo su - trader

# Generate SSH key for GitHub
ssh-keygen -t ed25519 -C "trader@trading-vm" -f ~/.ssh/id_ed25519 -N ""
cat ~/.ssh/id_ed25519.pub
```

Add the public key to your GitHub repo:
- GitHub → Your Repo → Settings → Deploy keys → Add deploy key
- Title: `trading-vm` | Key: (paste the public key) | Allow write access: No

```bash
# Test the connection
ssh -T git@github.com

# Clone
git clone git@github.com:YOUR_USER/UncleJV2.git /opt/trading
```

---

## Step 5 — Create the .env file

```bash
cd /opt/trading/trading_system
cp .env.example .env
nano .env   # or vim .env
```

Fill in all values:

```
ALPACA_KEY=your_paper_key
ALPACA_SECRET=your_paper_secret
ALPACA_PAPER=true
TELEGRAM_TOKEN=your_bot_token
TELEGRAM_CHAT_ID=your_chat_id

# Required by backup.sh — path to your cloned backup repo
DB_BACKUP_REPO=/opt/trading/db_backup
```

Protect the file:
```bash
chmod 600 /opt/trading/trading_system/.env
```

---

## Step 6 — Run install.sh

```bash
bash /opt/trading/trading_system/deploy/install.sh
```

This will:
1. Create the Python venv and install requirements (~3–5 min on e2-micro)
2. Initialise the SQLite DB
3. Verify the Alpaca connection (prints your paper equity)
4. Install systemd services and crontab

Watch for errors. The script will exit non-zero if anything fails.

---

## Step 7 — Verify everything in dry-run

Run each step manually and confirm the output before enabling automation:

```bash
cd /opt/trading/trading_system
source .venv/bin/activate

# Full data load (~3 min)
python -m data.ingest
# Expect: "Bars: 15450 rows written, 0 errors" (first run)

# Regime
python -m systems.regime
# Expect: regime printed, written to DB

# Screener
python -m systems.screener
# Expect: watchlist printed and written to DB

# Market open dry-run
python -m orchestrator.market_open
# Expect: "DRY-RUN" in header, orders written with status='dry_run'

# Monitor single cycle dry-run
python -m orchestrator.market_monitor --once --ignore-hours
# Expect: positions evaluated, no actual orders placed
```

All clear? Continue.

---

## Step 8 — Start the Streamlit dashboard

```bash
sudo systemctl start streamlit
sudo systemctl status streamlit   # should show: Active: active (running)
```

**Access from your Mac via SSH tunnel:**

```bash
# On your Mac (leave this terminal open):
gcloud compute ssh trading-vm --zone=us-central1-a --tunnel-through-iap \
  -- -L 8501:localhost:8501 -N

# Then open in your browser:
open http://localhost:8501
```

Or with a plain SSH key:
```bash
ssh -L 8501:localhost:8501 trader@EXTERNAL_IP -N
```

---

## Step 9 — Enable cron and market monitor

Crontab was installed by `install.sh`. Verify it's active:

```bash
crontab -l   # should show entries from crontab.txt
```

The systemd services are registered. The market monitor starts via cron
at 9:29 AM ET on trading days. The streamlit service auto-starts on boot.

Enable streamlit to survive reboots:
```bash
sudo systemctl enable streamlit
```

---

## Step 10 — Set up the backup repo (optional but recommended)

```bash
# Create a new private GitHub repo: UncleJV2-backup
# Add the trader SSH key as a deploy key WITH write access this time

# Clone it
git clone git@github.com:YOUR_USER/UncleJV2-backup.git /opt/trading/db_backup

# Test the backup script
bash /opt/trading/trading_system/deploy/backup.sh
```

---

## Ongoing Operations

### Check logs

```bash
# What ran last night
tail -50 /var/log/trading/nightly.log

# Market open decisions
tail -50 /var/log/trading/market_open.log

# Monitor activity
journalctl -u market-monitor --since today
# or:
tail -f /var/log/trading/market_monitor.log

# Dashboard
journalctl -u streamlit -n 30
```

### Kill switch

```bash
# Halt all trading immediately (checked by every orchestrator):
sudo touch /var/lock/trading_halt

# Resume:
sudo rm /var/lock/trading_halt
```

### Stop/restart the monitor manually

```bash
sudo systemctl stop market-monitor
sudo systemctl start market-monitor
sudo systemctl status market-monitor
```

### Pull latest code

```bash
cd /opt/trading
git pull
sudo systemctl restart streamlit
# cron jobs pick up changes automatically next run
```

### When you're ready to go live (after 30 days paper)

Edit the market-monitor service:
```bash
sudo nano /etc/systemd/system/market-monitor.service
# Change: Environment=DRY_RUN=true
# To:     Environment=DRY_RUN=false
sudo systemctl daemon-reload
```

Edit the market open cron entry:
```bash
crontab -e
# Change the market_open line to prepend: DRY_RUN=false
```

**Do not flip live until you have reviewed 30 days of dry-run logs and
are satisfied with the regime, screener, and sizing decisions.**

---

## e2-micro Resource Notes

| Resource | Limit | Notes |
|---|---|---|
| RAM | 1 GB | 2 GB swap added by setup_vm.sh |
| vCPU | 0.25 (burst to 2) | Python ingest is single-threaded; fine |
| Disk | 30 GB | DB grows ~5 MB/day; fine for years |
| Network | 1 GB/month free egress | yfinance + Alpaca calls are minimal |

The initial `data.ingest` run (50 tickers × 300 bars) takes ~3–5 minutes
on e2-micro due to swap. Subsequent nightly incremental runs take ~20 seconds.

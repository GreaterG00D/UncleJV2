#!/bin/bash
# backup.sh — nightly SQLite backup to a private git repo.
# Runs as trader user via cron at 11 PM ET.
# Requires a separate private GitHub repo (DB_BACKUP_REPO in .env).
#
# Setup (one time):
#   1. Create a private GitHub repo, e.g. UncleJV2-backup
#   2. Add the trader SSH public key as a deploy key with write access
#   3. Clone it: git clone git@github.com:YOU/UncleJV2-backup.git /opt/trading/db_backup
#   4. Set DB_BACKUP_REPO=/opt/trading/db_backup in .env

set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$APP_DIR/.env"

DB_FILE="$APP_DIR/data/trading.db"
BACKUP_REPO="${DB_BACKUP_REPO:-/opt/trading/db_backup}"
LOG_PREFIX="[backup $(date '+%Y-%m-%d %H:%M')]"

# ── Validate ─────────────────────────────────────────────────────────────────
if [ ! -f "$DB_FILE" ]; then
  echo "$LOG_PREFIX ERROR: DB not found at $DB_FILE"
  exit 1
fi

if [ ! -d "$BACKUP_REPO/.git" ]; then
  echo "$LOG_PREFIX ERROR: Backup repo not found at $BACKUP_REPO"
  echo "$LOG_PREFIX Run: git clone git@github.com:YOU/UncleJV2-backup.git $BACKUP_REPO"
  exit 1
fi

# ── Copy DB ───────────────────────────────────────────────────────────────────
DATE=$(date '+%Y-%m-%d')
BACKUP_FILE="$BACKUP_REPO/trading_${DATE}.db"

# Use SQLite's backup API (safe for a live DB)
sqlite3 "$DB_FILE" ".backup '$BACKUP_FILE'"
echo "$LOG_PREFIX DB backed up → trading_${DATE}.db  ($(du -sh "$BACKUP_FILE" | cut -f1))"

# ── Prune old backups (keep 30 days) ─────────────────────────────────────────
find "$BACKUP_REPO" -name "trading_*.db" -mtime +30 -delete
KEPT=$(find "$BACKUP_REPO" -name "trading_*.db" | wc -l)
echo "$LOG_PREFIX Kept $KEPT backup file(s) after pruning."

# ── Git commit and push ───────────────────────────────────────────────────────
cd "$BACKUP_REPO"
git add .

if git diff --cached --quiet; then
  echo "$LOG_PREFIX Nothing changed in git index, skipping commit."
else
  git commit -m "backup $DATE"
  git push origin main
  echo "$LOG_PREFIX Pushed to remote."
fi

echo "$LOG_PREFIX Done."

#!/bin/bash
# health_check.sh — verifies cron jobs ran recently; Telegram-alerts if silent.
# Runs at 10 AM and 5 PM ET Mon–Fri via cron.

set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DB="$APP_DIR/data/trading.db"
source "$APP_DIR/.env"

LOG_PREFIX="[health $(date '+%Y-%m-%d %H:%M')]"
ALERTS=()

# ── Helper: send Telegram alert ───────────────────────────────────────────────
_alert() {
  local msg="$1"
  echo "$LOG_PREFIX ALERT: $msg"
  curl -s "https://api.telegram.org/bot${TELEGRAM_TOKEN}/sendMessage" \
    --data-urlencode "chat_id=${TELEGRAM_CHAT_ID}" \
    --data-urlencode "text=[UncleJV2 HEALTH] $msg" \
    > /dev/null
}

# ── Check 1: nightly pipeline ran in the last 25 hours ───────────────────────
NIGHTLY_OK=$(sqlite3 "$DB" \
  "SELECT COUNT(*) FROM system_runs
   WHERE job_name='orchestrator.nightly'
   AND status='success'
   AND started_at >= datetime('now','-25 hours')" 2>/dev/null || echo 0)

if [ "$NIGHTLY_OK" -lt 1 ]; then
  ALERTS+=("Nightly pipeline has NOT run successfully in 25 hours.")
else
  echo "$LOG_PREFIX Nightly: OK"
fi

# ── Check 2: data.ingest ran today ───────────────────────────────────────────
INGEST_OK=$(sqlite3 "$DB" \
  "SELECT COUNT(*) FROM system_runs
   WHERE job_name='data.ingest'
   AND status IN ('success','partial')
   AND DATE(started_at)=DATE('now')" 2>/dev/null || echo 0)

if [ "$INGEST_OK" -lt 1 ]; then
  ALERTS+=("data.ingest did not run today.")
else
  echo "$LOG_PREFIX Ingest: OK"
fi

# ── Check 3: any job errored today ───────────────────────────────────────────
ERRORS=$(sqlite3 "$DB" \
  "SELECT job_name || ': ' || COALESCE(error_message,'(no message)')
   FROM system_runs
   WHERE status='error'
   AND DATE(started_at)=DATE('now')" 2>/dev/null || echo "")

if [ -n "$ERRORS" ]; then
  while IFS= read -r line; do
    ALERTS+=("Job error today — $line")
  done <<< "$ERRORS"
fi

# ── Check 4: kill switch is NOT set (unexpected) ─────────────────────────────
if [ -f /var/lock/trading_halt ]; then
  ALERTS+=("KILL SWITCH is active (/var/lock/trading_halt exists).")
fi

# ── Check 5: streamlit service is running ────────────────────────────────────
if ! systemctl is-active --quiet streamlit 2>/dev/null; then
  ALERTS+=("Streamlit dashboard service is not running.")
fi

# ── Check 6: DB file size sanity (should be > 1 MB after first ingest) ───────
if [ -f "$DB" ]; then
  DB_BYTES=$(stat -c%s "$DB" 2>/dev/null || echo 0)
  if [ "$DB_BYTES" -lt 1048576 ]; then
    ALERTS+=("DB file is suspiciously small ($(( DB_BYTES / 1024 )) KB) — ingest may not have run.")
  fi
fi

# ── Fire alerts ───────────────────────────────────────────────────────────────
if [ "${#ALERTS[@]}" -gt 0 ]; then
  for msg in "${ALERTS[@]}"; do
    _alert "$msg"
  done
  echo "$LOG_PREFIX ${#ALERTS[@]} alert(s) sent."
else
  echo "$LOG_PREFIX All checks passed."
fi

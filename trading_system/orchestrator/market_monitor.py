"""
Market monitor — polls open positions every 60 seconds and evaluates exits.

DRY_RUN mode (default): logs decisions only, writes dry_run_* rows to orders.
Live mode: executes closes and stop replacements against Alpaca paper account.

Run:
    python -m orchestrator.market_monitor               # dry-run, full session loop
    python -m orchestrator.market_monitor --once        # one evaluation cycle (for testing)
    python -m orchestrator.market_monitor --once --ignore-hours  # skip market-hours check
    DRY_RUN=false python -m orchestrator.market_monitor # live (paper)

The monitor exits cleanly at 4:00 PM ET, on kill-switch, or on Ctrl-C.
"""

import argparse
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent.parent))

import kill_switch
from brokers.alpaca_client import AlpacaClient
from config.loader import rules as load_rules
from db.models import get_db, init_db, insert_system_run, finish_system_run
from notifications.telegram import send as tg_send
from systems.exits import ExitAction, PositionState, evaluate
from systems.regime import get_strategy_for_regime

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

DRY_RUN = os.getenv("DRY_RUN", "true").strip().lower() != "false"
ET = ZoneInfo("America/New_York")
POLL_INTERVAL_SEC = 60


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------

def _latest_atr(ticker: str) -> float | None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT atr14 FROM indicators WHERE ticker = ? AND atr14 IS NOT NULL "
            "ORDER BY date DESC LIMIT 1",
            (ticker,),
        ).fetchone()
    return float(row[0]) if row else None


def _open_trade_record(ticker: str) -> dict | None:
    """Return the most recent open trade for ticker from the trades table, or None."""
    with get_db() as conn:
        row = conn.execute(
            """SELECT entry_date, entry_price, stop_loss, target, shares, hold_days
               FROM trades WHERE ticker = ? AND exit_date IS NULL
               ORDER BY id DESC LIMIT 1""",
            (ticker,),
        ).fetchone()
    if not row:
        return None
    return {
        "entry_date": row[0], "entry_price": row[1],
        "stop_loss": row[2], "target": row[3],
        "shares": row[4], "hold_days": row[5],
    }


def _current_regime() -> str:
    """Read latest regime from DB; fall back to 'chop' if none recorded."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT regime FROM regime_history ORDER BY date DESC LIMIT 1"
        ).fetchone()
    return row[0] if row else "chop"


def _log_order(ticker, action_label, qty, price, reason, dry_run) -> None:
    status = f"dry_run_{action_label}" if dry_run else action_label
    with get_db() as conn:
        conn.execute(
            """INSERT INTO orders
               (ticker, side, qty, order_type, limit_price, status,
                rejection_reason, submitted_at)
               VALUES (?, 'sell', ?, 'market', ?, ?, ?, datetime('now'))""",
            (ticker, qty, price, status, reason),
        )


def _update_db_stop(ticker: str, new_stop: float) -> None:
    with get_db() as conn:
        conn.execute(
            "UPDATE trades SET stop_loss = ? WHERE ticker = ? AND exit_date IS NULL",
            (new_stop, ticker),
        )


def _close_db_trade(ticker: str, exit_price: float, exit_reason: str) -> None:
    today = date.today().isoformat()
    with get_db() as conn:
        row = conn.execute(
            """SELECT id, entry_price, shares, stop_loss, entry_date
               FROM trades WHERE ticker = ? AND exit_date IS NULL
               ORDER BY id DESC LIMIT 1""",
            (ticker,),
        ).fetchone()
        if not row:
            return
        trade_id, entry, shares, stop, entry_date = row
        pnl = (exit_price - entry) * shares
        pnl_pct = (exit_price / entry - 1) * 100 if entry else 0
        r_risk = entry - stop if stop else 1
        r_multiple = (exit_price - entry) / r_risk if r_risk > 0 else 0
        try:
            hold_days = (date.today() - date.fromisoformat(entry_date)).days
        except Exception:
            hold_days = None
        conn.execute(
            """UPDATE trades SET
               exit_date = ?, exit_price = ?, pnl = ?, pnl_pct = ?,
               r_multiple = ?, hold_days = ?, exit_reason = ?
               WHERE id = ?""",
            (today, exit_price, round(pnl, 2), round(pnl_pct, 2),
             round(r_multiple, 2), hold_days, exit_reason, trade_id),
        )


# ---------------------------------------------------------------------------
# Position state builder
# ---------------------------------------------------------------------------

def _build_state(alpaca_pos, rules_cfg: dict) -> PositionState:
    """
    Construct a PositionState from an Alpaca position object.
    Prefers data from the trades table; falls back to estimates for
    positions the system didn't open itself.
    """
    ticker = alpaca_pos.symbol
    shares = int(float(alpaca_pos.qty))
    entry = float(alpaca_pos.avg_entry_price)
    current = float(alpaca_pos.current_price)

    atr = _latest_atr(ticker)
    if atr is None:
        atr = current * 0.02  # 2% fallback when no indicator data

    trade = _open_trade_record(ticker)

    if trade:
        initial_stop = trade["stop_loss"] or round(entry - 2 * atr, 2)
        current_stop = trade["stop_loss"] or initial_stop
        target = trade["target"] or round(entry + 3 * (entry - initial_stop), 2)
        entry_date = trade["entry_date"] or date.today().isoformat()
        try:
            hold_days = (date.today() - date.fromisoformat(entry_date)).days
        except Exception:
            hold_days = 0
    else:
        # Position not tracked in trades table — estimate from ATR
        initial_stop = round(entry - 2 * atr, 2)
        current_stop = initial_stop
        target = round(entry + 3 * (entry - initial_stop), 2)
        entry_date = date.today().isoformat()
        hold_days = 0

    return PositionState(
        ticker=ticker,
        shares=shares,
        entry_price=entry,
        current_price=current,
        current_stop=current_stop,
        initial_stop=initial_stop,
        target_price=target,
        entry_date=entry_date,
        atr=atr,
        hold_days=hold_days,
    )


# ---------------------------------------------------------------------------
# Act on exit decisions
# ---------------------------------------------------------------------------

def _act(pos: PositionState, action: ExitAction, client: AlpacaClient) -> None:
    """Execute or dry-run-log an exit action. Writes to orders table either way."""
    ticker = pos.ticker

    if action.action == "hold":
        return  # nothing to do

    if action.action == "update_stop":
        new_stop = action.new_stop_price
        print(f"  {ticker:<6}  TRAIL STOP  ${pos.current_stop:.2f} → ${new_stop:.2f}"
              f"  ({action.reason})")
        _log_order(ticker, "update_stop", pos.shares, new_stop, action.reason, DRY_RUN)
        if not DRY_RUN:
            client.replace_stop_order(ticker, pos.shares, new_stop)
        _update_db_stop(ticker, new_stop)

    elif action.action in ("close", "time_stop"):
        price = pos.current_price
        print(f"  {ticker:<6}  CLOSE  @ ${price:.2f}  ({action.reason})"
              f"  P&L ${pos.pnl_dollars:+,.0f}  {pos.unrealized_R:+.2f}R")
        _log_order(ticker, "close", pos.shares, price, action.reason, DRY_RUN)
        if not DRY_RUN:
            client.close_position(ticker)
        _close_db_trade(ticker, price, action.reason)
        try:
            tg_send(f"{'[DRY] ' if DRY_RUN else ''}CLOSE {ticker} @ ${price:.2f}"
                    f"  {action.reason}  P&L ${pos.pnl_dollars:+,.0f}")
        except Exception:
            pass

    elif action.action == "regime_exit":
        print(f"  {ticker:<6}  REGIME EXIT  @ ${pos.current_price:.2f}  ({action.reason})")
        _log_order(ticker, "regime_exit", pos.shares, pos.current_price, action.reason, DRY_RUN)
        if not DRY_RUN:
            client.close_position(ticker)
        _close_db_trade(ticker, pos.current_price, action.reason)


# ---------------------------------------------------------------------------
# One evaluation cycle
# ---------------------------------------------------------------------------

def _poll(client: AlpacaClient, rules_cfg: dict, regime: str) -> list[dict]:
    """
    Fetch all open positions, evaluate each, act. Returns list of action dicts.
    """
    positions = client.get_positions()
    time_stop_days = rules_cfg.get("time_stop_days", 10)

    if not positions:
        print("  No open positions.")
        return []

    regime_exit_triggered = False
    results = []

    for alpaca_pos in positions:
        pos = _build_state(alpaca_pos, rules_cfg)
        action = evaluate(pos, regime, time_stop_days)

        if action.action == "regime_exit" and not regime_exit_triggered:
            regime_exit_triggered = True

        # Print status line for every position
        pnl_str = f"P&L ${pos.pnl_dollars:+,.0f} ({pos.unrealized_R:+.2f}R)"
        print(f"  {pos.ticker:<6}  ${pos.current_price:<8.2f}  {pnl_str:<28}"
              f"  stop ${pos.current_stop:.2f}  → {action.action.upper()}: {action.reason}")

        _act(pos, action, client)
        results.append({"ticker": pos.ticker, "action": action.action, "reason": action.reason})

    # Regime exit: close everything at once (more efficient than one-by-one)
    if regime_exit_triggered and not DRY_RUN:
        print(f"\n  [REGIME EXIT] Flattening all positions — {regime}")
        client.close_all_positions()
    elif regime_exit_triggered:
        print(f"\n  [DRY-RUN REGIME EXIT] Would flatten all — {regime}")

    return results


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

def _is_market_hours() -> bool:
    now = datetime.now(ET)
    if now.weekday() >= 5:  # Saturday=5, Sunday=6
        return False
    t = now.time()
    from datetime import time as dtime
    return dtime(9, 30) <= t <= dtime(16, 0)


def _minutes_to_close() -> float:
    now = datetime.now(ET)
    close = now.replace(hour=16, minute=0, second=0, microsecond=0)
    return max(0.0, (close - now).total_seconds() / 60)


def run(once: bool = False, ignore_hours: bool = False) -> None:
    kill_switch.check()
    init_db()

    rules_cfg = load_rules()
    client = AlpacaClient(paper=True)
    mode = "DRY-RUN" if DRY_RUN else "LIVE (PAPER)"
    run_id = insert_system_run("orchestrator.market_monitor")

    print(f"\n{'='*54}")
    print(f"  MARKET MONITOR — {mode}")
    print(f"  {'Single cycle' if once else 'Session loop (Ctrl-C to stop)'}")
    print(f"{'='*54}")

    try:
        iteration = 0
        while True:
            kill_switch.check()

            if not ignore_hours and not _is_market_hours():
                if once:
                    print("\nMarket closed. Use --ignore-hours to run anyway.")
                    break
                mins = _minutes_to_close()
                print(f"\r  Market closed — next check in 60s", end="", flush=True)
                time.sleep(60)
                continue

            iteration += 1
            now_str = datetime.now(ET).strftime("%H:%M:%S ET")
            regime = _current_regime()
            print(f"\n[{now_str}]  iter={iteration}  regime={regime.upper()}"
                  f"  {'DRY-RUN' if DRY_RUN else 'LIVE'}")

            _poll(client, rules_cfg, regime)

            if once:
                break

            # Sleep until next poll, exit if market closes in between
            if _minutes_to_close() < 2:
                print("\n  Market close — shutting down monitor.")
                break
            time.sleep(POLL_INTERVAL_SEC)

    except KeyboardInterrupt:
        print("\n\nInterrupted by user.")
    except SystemExit:
        finish_system_run(run_id, "halted", "kill switch")
        raise
    except Exception as exc:
        import traceback
        traceback.print_exc()
        finish_system_run(run_id, "error", str(exc))
        sys.exit(1)

    finish_system_run(run_id, "dry_run" if DRY_RUN else "success")
    print(f"\nMonitor stopped. Ran {iteration} cycle(s).")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Market monitor")
    parser.add_argument("--once", action="store_true",
                        help="Run one evaluation cycle then exit")
    parser.add_argument("--ignore-hours", action="store_true",
                        help="Skip market-hours check (for testing outside hours)")
    args = parser.parse_args()
    run(once=args.once, ignore_hours=args.ignore_hours)

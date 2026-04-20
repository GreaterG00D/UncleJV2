"""
Market open orchestrator.

DRY_RUN mode is the default and must be explicitly disabled:
    DRY_RUN=false python -m orchestrator.market_open

In dry-run mode: logs intended orders, writes status='dry_run' to orders table.
In live mode:    submits bracket orders to Alpaca, writes status='submitted'.

Run:
    python -m orchestrator.market_open            # dry-run (default)
    DRY_RUN=false python -m orchestrator.market_open  # LIVE — paper only until flag lifted
"""

import os
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import kill_switch
from brokers.alpaca_client import AlpacaClient
from config.loader import rules as load_rules
from db.models import get_db, init_db, insert_system_run, finish_system_run
from notifications.telegram import send as tg_send
from systems.gating import gate, log_blocked
from systems.sizing import size

# ---------------------------------------------------------------------------
# DRY_RUN guard — must be explicitly disabled
# ---------------------------------------------------------------------------
DRY_RUN = os.getenv("DRY_RUN", "true").strip().lower() != "false"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _load_watchlist(target_date: str) -> list[dict]:
    """
    Read today's watchlist, deduplicate by ticker (keep highest-score row),
    return sorted by score descending.
    """
    with get_db() as conn:
        rows = conn.execute(
            """SELECT ticker, setup_type, entry_price, stop_price, target_price, score, regime
               FROM watchlist WHERE date = ? ORDER BY score DESC""",
            (target_date,),
        ).fetchall()

    by_ticker: dict[str, dict] = {}
    for r in rows:
        t = r[0]
        if t not in by_ticker:
            by_ticker[t] = {
                "ticker": t, "setup_type": r[1],
                "entry_price": r[2], "stop_price": r[3],
                "target_price": r[4], "score": r[5], "regime": r[6],
            }
    return sorted(by_ticker.values(), key=lambda x: x["score"], reverse=True)


def _open_positions(client: AlpacaClient) -> tuple[set[str], int]:
    """Returns (set of held tickers, count)."""
    positions = client.get_positions()
    tickers = {p.symbol for p in positions}
    return tickers, len(tickers)


def _write_order(ticker, setup_type, qty, entry, stop, target, status, alpaca_id=None) -> None:
    with get_db() as conn:
        conn.execute(
            """INSERT INTO orders
               (ticker, side, qty, order_type, limit_price, stop_price,
                status, alpaca_order_id, submitted_at)
               VALUES (?, 'buy', ?, 'limit', ?, ?, ?, ?, datetime('now'))""",
            (ticker, qty, entry, stop, status, alpaca_id),
        )


# ---------------------------------------------------------------------------
# Core pipeline
# ---------------------------------------------------------------------------

def run() -> dict:
    kill_switch.check()

    today = date.today().isoformat()
    rules_cfg = load_rules()
    client = AlpacaClient(paper=True)

    account = client.get_account()
    equity = float(account.equity)
    open_tickers, n_open = _open_positions(client)

    watchlist = _load_watchlist(today)

    mode_label = "DRY-RUN" if DRY_RUN else "LIVE (PAPER)"
    print(f"\n{'='*56}")
    print(f"  MARKET OPEN ORCHESTRATOR — {mode_label}")
    print(f"  Date   : {today}")
    print(f"  Equity : ${equity:,.2f}")
    print(f"  Open   : {n_open} positions  {sorted(open_tickers) or '(none)'}")
    print(f"  Watch  : {len(watchlist)} candidates")
    print(f"{'='*56}\n")

    if not watchlist:
        print("No watchlist entries for today. Run nightly pipeline first.")
        return {"submitted": 0, "blocked": 0, "dry_run": DRY_RUN}

    submitted, blocked_count = [], []

    for w in watchlist:
        ticker     = w["ticker"]
        entry      = w["entry_price"]
        stop       = w["stop_price"]
        setup      = w["setup_type"]

        # --- Size ---
        sz = size(entry, stop, equity, rules_cfg)
        if sz.blocked:
            print(f"  {ticker:<6}  BLOCKED (sizing): {sz.reason}")
            log_blocked(ticker, type("R", (), {"rule_name": "sizing", "detail": sz.reason})(),
                        0, stop)
            blocked_count.append(ticker)
            continue

        # --- Gate ---
        g = gate(
            ticker=ticker,
            entry_price=entry,
            stop_price=stop,
            shares=sz.shares,
            risk_dollars=sz.risk_dollars,
            equity=equity,
            open_tickers=open_tickers,
            n_open_positions=n_open + len(submitted),
            rules_cfg=rules_cfg,
        )
        if not g.passed:
            print(f"  {ticker:<6}  BLOCKED ({g.rule_name}): {g.detail}")
            log_blocked(ticker, g, sz.position_value, stop)
            blocked_count.append(ticker)
            continue

        # --- Order ---
        if DRY_RUN:
            _write_order(ticker, setup, sz.shares, entry, sz.stop_price,
                         sz.target_price, "dry_run")
            print(
                f"  {ticker:<6}  DRY-RUN  {sz.shares:>3} shares @ ${entry:.2f}"
                f"  stop ${sz.stop_price:.2f}  target ${sz.target_price:.2f}"
                f"  risk ${sz.risk_dollars:.0f} ({sz.risk_pct*100:.2f}%)"
                f"  [{setup}]"
            )
            submitted.append({"ticker": ticker, "sz": sz, "setup": setup})

        else:
            try:
                order = client.submit_bracket_order(
                    symbol=ticker,
                    qty=sz.shares,
                    side="buy",
                    limit_price=entry,
                    stop_loss_price=sz.stop_price,
                    take_profit_price=sz.target_price,
                )
                alpaca_id = str(order.id)
                _write_order(ticker, setup, sz.shares, entry, sz.stop_price,
                             sz.target_price, "submitted", alpaca_id)
                # Add to open_tickers so heat accumulates correctly
                open_tickers.add(ticker)
                print(
                    f"  {ticker:<6}  SUBMITTED  {sz.shares:>3} shares @ ${entry:.2f}"
                    f"  stop ${sz.stop_price:.2f}  target ${sz.target_price:.2f}"
                    f"  id={alpaca_id[:8]}…  [{setup}]"
                )
                submitted.append({"ticker": ticker, "sz": sz, "setup": setup})
            except Exception as exc:
                print(f"  {ticker:<6}  ERROR submitting: {exc}")
                _write_order(ticker, setup, sz.shares, entry, sz.stop_price,
                             sz.target_price, "error")
                blocked_count.append(ticker)

    # --- Summary ---
    total_risk = sum(s["sz"].risk_dollars for s in submitted)
    print(f"\n  {'Would submit' if DRY_RUN else 'Submitted'}: {len(submitted)} orders")
    print(f"  Blocked  : {len(blocked_count)}")
    print(f"  Total risk at stake: ${total_risk:,.0f}  "
          f"({total_risk/equity*100:.2f}% of equity)")

    # --- Telegram ---
    if submitted:
        lines = [f"{'[DRY-RUN] ' if DRY_RUN else ''}Market Open {today}",
                 f"Equity: ${equity:,.0f}"]
        for s in submitted:
            sz = s["sz"]
            lines.append(
                f"{'~' if DRY_RUN else '✓'} {s['ticker']}  "
                f"{sz.shares}sh @ ${sz.entry_price}  "
                f"stop ${sz.stop_price}  tgt ${sz.target_price}  "
                f"[{s['setup']}]"
            )
        lines.append(f"Total risk: ${total_risk:,.0f} ({total_risk/equity*100:.2f}%)")
        try:
            tg_send("\n".join(lines))
        except Exception:
            pass  # Telegram optional; don't fail the run

    return {"submitted": len(submitted), "blocked": len(blocked_count), "dry_run": DRY_RUN}


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    init_db()
    run_id = insert_system_run("orchestrator.market_open")
    try:
        result = run()
        status = "dry_run" if result["dry_run"] else "success"
        finish_system_run(run_id, status)
    except SystemExit:
        finish_system_run(run_id, "halted", "kill switch active")
        raise
    except Exception as exc:
        import traceback
        traceback.print_exc()
        finish_system_run(run_id, "error", str(exc))
        sys.exit(1)

"""
Rule-based gate that decides whether a proposed trade is allowed.

All checks are pure functions that take data — no I/O, no DB access.
The one exception is portfolio_heat_from_db(), which reads open trades.

Gate order (fail-fast):
  1. Stop loss present
  2. Not already in ticker
  3. Position count cap
  4. Portfolio heat cap
"""

from __future__ import annotations
from dataclasses import dataclass

from db.models import get_db


@dataclass
class GateResult:
    passed: bool
    rule_name: str | None = None
    detail: str | None = None


def portfolio_heat_pct(equity: float) -> float:
    """
    Sum of (entry_price - stop_loss) * shares across all open trades,
    expressed as % of equity. Returns 0.0 if no open trades.
    """
    if equity <= 0:
        return 0.0
    with get_db() as conn:
        rows = conn.execute(
            "SELECT entry_price, stop_loss, shares FROM trades WHERE exit_date IS NULL"
        ).fetchall()
    at_risk = sum(
        (r[0] - r[1]) * r[2]
        for r in rows
        if r[1] is not None and r[0] > r[1]
    )
    return at_risk / equity


def gate(
    ticker: str,
    entry_price: float,
    stop_price: float,
    shares: int,
    risk_dollars: float,
    equity: float,
    open_tickers: set[str],      # tickers of current open positions
    n_open_positions: int,
    rules_cfg: dict,
) -> GateResult:
    """
    Returns GateResult(passed=True) or GateResult(passed=False, rule_name, detail).
    Writes nothing — caller is responsible for logging to blocked_trades.
    """

    # 1. Stop loss required
    if rules_cfg.get("require_stop_loss", True):
        if stop_price is None or stop_price <= 0:
            return GateResult(False, "no_stop_loss", f"{ticker}: stop_price missing or zero")

    # 2. Risk direction valid
    if entry_price <= stop_price:
        return GateResult(False, "invalid_stop",
                          f"{ticker}: stop {stop_price:.2f} >= entry {entry_price:.2f}")

    # 3. Already in this ticker
    if ticker in open_tickers:
        return GateResult(False, "duplicate_position", f"Already hold {ticker}")

    # 4. Position count cap
    max_pos = rules_cfg.get("max_positions", 15)
    if n_open_positions >= max_pos:
        return GateResult(False, "max_positions",
                          f"At limit: {n_open_positions}/{max_pos} positions open")

    # 5. Portfolio heat cap
    max_heat = rules_cfg.get("max_portfolio_heat", 0.06)
    current_heat = portfolio_heat_pct(equity)
    new_heat = risk_dollars / equity if equity > 0 else 0
    if current_heat + new_heat > max_heat:
        return GateResult(False, "portfolio_heat",
                          f"Heat {(current_heat+new_heat)*100:.2f}% would exceed "
                          f"max {max_heat*100:.0f}%")

    return GateResult(passed=True)


def log_blocked(ticker: str, result: GateResult, proposed_size: float, proposed_stop: float) -> None:
    """Write a blocked trade to the blocked_trades table."""
    with get_db() as conn:
        conn.execute(
            """INSERT INTO blocked_trades
               (ticker, rule_name, rule_details, proposed_size, proposed_stop)
               VALUES (?, ?, ?, ?, ?)""",
            (ticker, result.rule_name, result.detail, proposed_size, proposed_stop),
        )

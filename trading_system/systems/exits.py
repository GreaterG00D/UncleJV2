"""
Exit evaluation logic — pure functions, no I/O.

Exit priority (highest to lowest):
  1. regime_exit   : bear or crisis regime → flatten all immediately
  2. stop_hit      : current price <= current_stop
  3. target_hit    : current price >= target_price (3R)
  4. trailing_stop : activates at 1R profit; trails at current - 2*ATR
  5. time_stop     : no meaningful progress (< 0.5R) after N days
  6. hold          : none of the above

R is always calculated from the INITIAL stop at entry, never the trailed stop.
This keeps R stable throughout the trade's life.
"""

from __future__ import annotations
from dataclasses import dataclass, field


@dataclass
class PositionState:
    ticker: str
    shares: int
    entry_price: float
    current_price: float
    current_stop: float     # active stop price (may have been trailed up)
    initial_stop: float     # stop set at entry — defines R, never changes
    target_price: float     # 3R target
    entry_date: str         # YYYY-MM-DD
    atr: float              # latest ATR14
    hold_days: int          # calendar days since entry

    @property
    def R(self) -> float:
        """Initial risk per share."""
        return self.entry_price - self.initial_stop

    @property
    def unrealized_R(self) -> float:
        """Current P&L expressed in R multiples."""
        return (self.current_price - self.entry_price) / self.R if self.R > 0 else 0.0

    @property
    def pnl_dollars(self) -> float:
        return (self.current_price - self.entry_price) * self.shares


@dataclass
class ExitAction:
    action: str                       # "hold" | "update_stop" | "close" | "regime_exit"
    reason: str
    new_stop_price: float | None = None
    urgency: str = "normal"           # "immediate" for regime_exit


def evaluate(
    pos: PositionState,
    regime: str,
    time_stop_days: int = 10,
) -> ExitAction:
    """
    Evaluate exit conditions for one position. Returns an ExitAction.
    Caller is responsible for acting on it (close, update stop, etc.).
    """
    if pos.R <= 0:
        # Entry price at or below stop — data problem, hold and surface it
        return ExitAction("hold", f"invalid_R: entry={pos.entry_price} stop={pos.initial_stop}")

    # 1. Regime exit — override everything
    if regime in ("bear", "crisis"):
        return ExitAction(
            "regime_exit",
            f"regime transitioned to {regime}",
            urgency="immediate",
        )

    # 2. Hard stop breached (shouldn't happen with bracket orders, but check)
    if pos.current_price <= pos.current_stop:
        return ExitAction("close", "stop_hit")

    # 3. Target hit
    if pos.current_price >= pos.target_price:
        return ExitAction("close", "target_hit")

    # 4. Trailing stop — activates once we're at or above 1R profit
    if pos.unrealized_R >= 1.0:
        proposed = round(pos.current_price - 2 * pos.atr, 2)
        if proposed > pos.current_stop:
            return ExitAction(
                "update_stop",
                f"trailing_stop at {pos.unrealized_R:.2f}R",
                new_stop_price=proposed,
            )

    # 5. Time stop — no meaningful progress after N days
    if pos.hold_days >= time_stop_days and pos.unrealized_R < 0.5:
        return ExitAction(
            "close",
            f"time_stop: {pos.hold_days}d elapsed, only {pos.unrealized_R:.2f}R",
        )

    return ExitAction(
        "hold",
        f"holding: {pos.unrealized_R:+.2f}R  day {pos.hold_days}  "
        f"stop ${pos.current_stop:.2f}",
    )

"""
Fixed-fractional position sizing.

Formula:
  risk_per_share  = entry_price - stop_price
  shares_by_risk  = floor(equity * max_risk_per_trade / risk_per_share)
  shares_by_size  = floor(equity * max_position_pct / entry_price)
  shares          = min(shares_by_risk, shares_by_size)
  target_price    = entry + 3 * risk_per_share  (3R)
"""

from __future__ import annotations
import math
from dataclasses import dataclass


@dataclass
class SizeResult:
    shares: int
    entry_price: float
    stop_price: float
    target_price: float       # entry + 3R
    risk_per_share: float
    risk_dollars: float
    position_value: float
    risk_pct: float           # risk_dollars / equity, expressed as decimal
    blocked: bool = False
    reason: str | None = None


def size(entry_price: float, stop_price: float, equity: float, rules_cfg: dict) -> SizeResult:
    """
    Compute share count and derived prices for a long entry.
    Returns a SizeResult; check .blocked before using.
    """
    risk_per_share = entry_price - stop_price
    if risk_per_share <= 0:
        return SizeResult(
            shares=0, entry_price=entry_price, stop_price=stop_price,
            target_price=entry_price, risk_per_share=0,
            risk_dollars=0, position_value=0, risk_pct=0,
            blocked=True, reason=f"stop {stop_price:.2f} >= entry {entry_price:.2f}",
        )

    max_risk_pct    = rules_cfg.get("max_risk_per_trade", 0.01)
    max_pos_pct     = rules_cfg.get("max_position_pct", 0.10)
    max_risk_dol    = equity * max_risk_pct
    max_pos_dol     = equity * max_pos_pct

    shares_by_risk  = math.floor(max_risk_dol / risk_per_share)
    shares_by_size  = math.floor(max_pos_dol / entry_price)
    shares          = min(shares_by_risk, shares_by_size)

    if shares < 1:
        return SizeResult(
            shares=0, entry_price=entry_price, stop_price=stop_price,
            target_price=entry_price, risk_per_share=risk_per_share,
            risk_dollars=0, position_value=0, risk_pct=0,
            blocked=True, reason="position too small (< 1 share after sizing)",
        )

    target_price  = round(entry_price + 3 * risk_per_share, 2)
    risk_dollars  = round(shares * risk_per_share, 2)
    position_val  = round(shares * entry_price, 2)
    risk_pct      = risk_dollars / equity if equity > 0 else 0

    return SizeResult(
        shares=shares,
        entry_price=round(entry_price, 2),
        stop_price=round(stop_price, 2),
        target_price=target_price,
        risk_per_share=round(risk_per_share, 2),
        risk_dollars=risk_dollars,
        position_value=position_val,
        risk_pct=risk_pct,
        blocked=False,
    )

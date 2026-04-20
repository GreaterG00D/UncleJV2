"""
Deterministic setup classifier.

Each function is a pure predicate — no I/O, no DB access.
classify_setups() is the single entry point used by the screener pipeline.

Setup rules (from ARCHITECTURE.md + scope):
  trend_pullback : price > MA200, within 2% of MA20 or MA50, RSI 40-65
  breakout       : close > max(prior 20-bar highs), volume_ratio > 1.5
  mean_reversion : RSI < 30, price > MA200
  base_breakout  : stdev(last 20 closes) / mean < 3%, volume_ratio > 1.5
"""

from __future__ import annotations
import statistics
from typing import NamedTuple


class BarSnap(NamedTuple):
    """Minimal bar fields needed for setup detection."""
    high: float
    close: float
    volume: float


def _near(price: float, ma: float | None, pct: float = 0.02) -> bool:
    return ma is not None and abs(price - ma) / ma <= pct


def is_trend_pullback(
    close: float,
    ma20: float | None,
    ma50: float | None,
    ma200: float | None,
    rsi14: float | None,
) -> bool:
    if not (ma200 and close > ma200):
        return False
    if rsi14 is None or not (40 <= rsi14 <= 65):
        return False
    return _near(close, ma20) or _near(close, ma50)


def is_breakout(
    close: float,
    volume_ratio: float | None,
    prior_bars: list[BarSnap],   # 20 bars BEFORE today, descending order
) -> bool:
    if volume_ratio is None or volume_ratio <= 1.5:
        return False
    if len(prior_bars) < 10:  # need meaningful lookback
        return False
    max_prior_high = max(b.high for b in prior_bars)
    return close > max_prior_high


def is_mean_reversion(
    close: float,
    ma200: float | None,
    rsi14: float | None,
) -> bool:
    return bool(ma200 and close > ma200 and rsi14 is not None and rsi14 < 30)


def is_base_breakout(
    recent_closes: list[float],  # last 20 closes including today, ascending
    volume_ratio: float | None,
    consolidation_pct: float = 0.03,
) -> bool:
    if volume_ratio is None or volume_ratio <= 1.5:
        return False
    if len(recent_closes) < 20:
        return False
    mean = statistics.mean(recent_closes)
    if mean == 0:
        return False
    std = statistics.stdev(recent_closes)
    return (std / mean) < consolidation_pct


def classify_setups(
    close: float,
    ma20: float | None,
    ma50: float | None,
    ma200: float | None,
    rsi14: float | None,
    volume_ratio: float | None,
    recent_bars: list[BarSnap],  # last 21 bars, index 0 = today, descending
) -> list[str]:
    """
    Returns a list of matching setup type strings (may be empty).
    recent_bars[0] is today's bar; recent_bars[1:] are the prior 20 bars.
    """
    setups: list[str] = []

    prior = recent_bars[1:]                            # exclude today
    closes_20 = [b.close for b in reversed(recent_bars)]  # ascending for stdev

    if is_trend_pullback(close, ma20, ma50, ma200, rsi14):
        setups.append("trend_pullback")

    if is_breakout(close, volume_ratio, prior):
        setups.append("breakout")

    if is_mean_reversion(close, ma200, rsi14):
        setups.append("mean_reversion")

    if is_base_breakout(closes_20, volume_ratio):
        setups.append("base_breakout")

    return setups

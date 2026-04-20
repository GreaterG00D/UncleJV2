"""
Deterministic regime classifier.

Rules (from ARCHITECTURE.md), evaluated in priority order:
  crisis      : VIX > 30 AND SPY < MA200
  bear        : SPY < MA200 AND breadth < 40%
  bull_trend  : SPY > MA200 AND SPY > MA50 AND breadth > 60%
  bull_pullback: SPY > MA200 AND SPY < MA50
  chop        : everything else

Breadth proxy: % of universe tickers whose latest close > their MA50
(true NYSE breadth requires paid data; this is a reasonable substitute).

Run:
    python -m systems.regime
"""

import json
import sys
from datetime import date
from pathlib import Path

import yfinance as yf

sys.path.insert(0, str(Path(__file__).parent.parent))

from config.loader import regime_strategy as load_regime_strategy
from db.models import get_db, init_db, insert_system_run, finish_system_run


# ---------------------------------------------------------------------------
# Data fetchers
# ---------------------------------------------------------------------------

def _fetch_spy_features() -> dict:
    """Pull 1 year of SPY history and compute MA50/MA200 from it."""
    raw = yf.Ticker("SPY").history(period="1y", auto_adjust=True)
    if raw.empty:
        raise RuntimeError("yfinance returned no SPY data")
    close = raw["Close"].dropna()
    if len(close) < 50:
        raise RuntimeError(f"Insufficient SPY history: {len(close)} bars")
    spy_close = float(close.iloc[-1])
    ma50 = float(close.rolling(50).mean().iloc[-1])
    # MA200 needs ~200 bars; 1y ≈ 252 bars so we have enough
    ma200 = float(close.rolling(200).mean().iloc[-1]) if len(close) >= 200 else None
    return {
        "spy_close": round(spy_close, 2),
        "spy_ma50": round(ma50, 2),
        "spy_ma200": round(ma200, 2) if ma200 else None,
    }


def _fetch_vix() -> float:
    """Pull latest VIX close."""
    raw = yf.Ticker("^VIX").history(period="5d", auto_adjust=True)
    if raw.empty:
        raise RuntimeError("yfinance returned no VIX data")
    return round(float(raw["Close"].dropna().iloc[-1]), 2)


def _compute_breadth() -> float | None:
    """
    % of universe tickers whose latest close > their latest MA50.
    Returns None when the indicators table is empty (before first ingest).
    """
    with get_db() as conn:
        row = conn.execute("""
            SELECT
                COUNT(*)                                                   AS total,
                SUM(CASE WHEN b.close > i.ma50 THEN 1.0 ELSE 0.0 END)    AS above
            FROM (
                SELECT ticker, MAX(date) AS max_date
                FROM   indicators
                WHERE  ma50 IS NOT NULL
                GROUP  BY ticker
            ) latest
            JOIN indicators i ON i.ticker = latest.ticker
                              AND i.date   = latest.max_date
            JOIN bars b       ON b.ticker  = i.ticker
                              AND b.date   = i.date
        """).fetchone()
    if not row or row[0] == 0:
        return None
    return round((row[1] / row[0]) * 100.0, 1)


# ---------------------------------------------------------------------------
# Classifier (pure function — no I/O, easy to unit-test)
# ---------------------------------------------------------------------------

def classify(
    spy_close: float,
    spy_ma50: float,
    spy_ma200: float | None,
    vix: float,
    breadth_pct: float | None,
) -> str:
    # When MA200 is unavailable (< 200 bars of history) treat SPY as below it
    # to be conservative.
    above_200 = (spy_close > spy_ma200) if spy_ma200 else False
    above_50 = spy_close > spy_ma50
    # Use 50 % as neutral when breadth data is unavailable
    breadth = breadth_pct if breadth_pct is not None else 50.0

    if vix > 30 and not above_200:
        return "crisis"
    if not above_200 and breadth < 40.0:
        return "bear"
    if above_200 and above_50 and breadth > 60.0:
        return "bull_trend"
    if above_200 and not above_50:
        return "bull_pullback"
    return "chop"


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def get_current_regime() -> dict:
    """
    Fetch live data, classify, and return:
        {
          "regime":   str,
          "date":     "YYYY-MM-DD",
          "features": { spy_close, spy_ma50, spy_ma200, vix, breadth_pct,
                        spy_vs_ma200_pct, spy_vs_ma50_pct },
        }
    """
    spy = _fetch_spy_features()
    vix = _fetch_vix()
    breadth = _compute_breadth()

    regime = classify(
        spy_close=spy["spy_close"],
        spy_ma50=spy["spy_ma50"],
        spy_ma200=spy["spy_ma200"],
        vix=vix,
        breadth_pct=breadth,
    )

    ma200 = spy["spy_ma200"]
    ma50 = spy["spy_ma50"]
    features = {
        **spy,
        "vix": vix,
        "breadth_pct": breadth,
        "spy_vs_ma200_pct": round((spy["spy_close"] / ma200 - 1) * 100, 2) if ma200 else None,
        "spy_vs_ma50_pct": round((spy["spy_close"] / ma50 - 1) * 100, 2),
    }

    return {
        "regime": regime,
        "date": date.today().isoformat(),
        "features": features,
    }


def write_regime(result: dict) -> None:
    """Upsert today's regime into regime_history (one row per date)."""
    with get_db() as conn:
        conn.execute(
            """INSERT OR REPLACE INTO regime_history (date, regime, features_json)
               VALUES (?, ?, ?)""",
            (result["date"], result["regime"], json.dumps(result["features"])),
        )


def get_strategy_for_regime(regime: str) -> dict:
    """
    Look up regime_strategy.yaml for the given regime and return:
        {
          "regime": str,
          "allowed_setups": list[str],
          "size_multiplier": float,
          "flatten_book": bool,
        }
    """
    cfg = load_regime_strategy().get(regime, {})
    return {
        "regime": regime,
        "allowed_setups": cfg.get("allowed_setups", []),
        "size_multiplier": cfg.get("size_multiplier", 0.0),
        "flatten_book": cfg.get("flatten_book", False),
    }


# ---------------------------------------------------------------------------
# CLI runner
# ---------------------------------------------------------------------------

def _print_result(result: dict, strategy: dict) -> None:
    f = result["features"]
    print(f"\n{'='*50}")
    print(f"  REGIME : {result['regime'].upper()}")
    print(f"  DATE   : {result['date']}")
    print(f"{'='*50}")
    print(f"\n  SPY")
    print(f"    Close  : ${f['spy_close']:>8.2f}")
    print(f"    MA50   : ${f['spy_ma50']:>8.2f}  ({f['spy_vs_ma50_pct']:+.1f}%)")
    ma200_str = f"${f['spy_ma200']:>8.2f}  ({f['spy_vs_ma200_pct']:+.1f}%)" if f["spy_ma200"] else "  N/A (< 200 bars)"
    print(f"    MA200  : {ma200_str}")
    print(f"\n  VIX    : {f['vix']:.2f}  {'[ELEVATED]' if f['vix'] > 30 else ''}")
    breadth_str = f"{f['breadth_pct']:.1f}%" if f['breadth_pct'] is not None else "N/A (run data.ingest first)"
    print(f"  Breadth: {breadth_str}  (% universe above MA50)")
    print(f"\n  Strategy for {result['regime']}:")
    print(f"    size_multiplier : {strategy['size_multiplier']}")
    print(f"    allowed_setups  : {strategy['allowed_setups'] or '(none — no new entries)'}")
    if strategy["flatten_book"]:
        print(f"    flatten_book    : TRUE — close all positions")
    print()


if __name__ == "__main__":
    init_db()
    run_id = insert_system_run("systems.regime")
    try:
        result = get_current_regime()
        write_regime(result)
        strategy = get_strategy_for_regime(result["regime"])
        _print_result(result, strategy)
        finish_system_run(run_id, "success")
    except Exception as exc:
        finish_system_run(run_id, "error", str(exc))
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)

"""
Screener + setup pipeline.

Scoring dimensions (0-25 each, max 100):
  trend      : position above MA200 / MA50 / MA20
  momentum   : RSI in optimal entry range (40-65 sweet spot)
  strength   : how far above MA200 — penalises overextension
  volume     : relative volume elevation (volume_ratio)

(no_earnings omitted — earnings calendar requires paid data; add when available)

Run full pipeline:
    python -m systems.screener
"""

import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from config.loader import rules, universe
from db.models import get_db, init_db, insert_system_run, finish_system_run
from systems.setup_classifier import BarSnap, classify_setups
from systems.regime import get_strategy_for_regime


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

def _score(close, ma20, ma50, ma200, rsi14, volume_ratio) -> float:
    score = 0.0

    # Trend (0-25): price position vs MAs
    if ma200 and close > ma200:
        score += 15
    if ma50 and close > ma50:
        score += 7
    if ma20 and close > ma20:
        score += 3

    # Momentum (0-25): RSI sweet spot for pullback entries
    if rsi14 is not None:
        if 45 <= rsi14 <= 65:
            score += 25
        elif 40 <= rsi14 < 45 or 65 < rsi14 <= 70:
            score += 16
        elif 30 <= rsi14 < 40 or 70 < rsi14 <= 80:
            score += 8
        else:
            score += 2

    # Strength (0-25): distance above MA200 — penalise overextension
    if ma200 and close > ma200:
        pct_above = (close / ma200 - 1) * 100
        if pct_above <= 5:
            score += 25
        elif pct_above <= 15:
            score += 18
        elif pct_above <= 25:
            score += 10
        else:
            score += 3

    # Volume (0-25): relative volume
    if volume_ratio is not None:
        if 1.5 <= volume_ratio <= 3.0:
            score += 25
        elif 1.2 <= volume_ratio < 1.5:
            score += 18
        elif 1.0 <= volume_ratio < 1.2:
            score += 10
        elif volume_ratio < 1.0:
            score += 4
        else:  # > 3.0 — possible news spike
            score += 18

    return round(score, 1)


# ---------------------------------------------------------------------------
# Data access
# ---------------------------------------------------------------------------

def _load_candidates(min_price: float, min_avg_volume: float) -> list[dict]:
    """
    Fetch latest indicators + bar data for every ticker in the universe.
    Applies hard filters for price and avg volume (vol_ma20 ≈ volume / volume_ratio).
    Returns list of dicts sorted descending by score.
    """
    tickers = universe().get("tickers", [])
    if not tickers:
        return []

    placeholders = ",".join("?" * len(tickers))
    with get_db() as conn:
        rows = conn.execute(f"""
            SELECT
                b.ticker, b.date, b.close, b.volume,
                i.ma20, i.ma50, i.ma200,
                i.rsi14, i.atr14, i.volume_ratio
            FROM (
                SELECT ticker, MAX(date) AS max_date
                FROM   bars
                WHERE  ticker IN ({placeholders})
                GROUP  BY ticker
            ) latest
            JOIN bars       b ON b.ticker = latest.ticker
                             AND b.date   = latest.max_date
            JOIN indicators i ON i.ticker = b.ticker
                             AND i.date   = b.date
            WHERE i.ma50         IS NOT NULL
              AND i.volume_ratio IS NOT NULL
              AND b.close        >= ?
        """, (*tickers, min_price)).fetchall()

    candidates = []
    for row in rows:
        ticker, bar_date, close, volume = row[0], row[1], row[2], row[3]
        ma20, ma50, ma200 = row[4], row[5], row[6]
        rsi14, atr14, volume_ratio = row[7], row[8], row[9]

        # Approximate 20-day avg volume: volume / volume_ratio
        if volume_ratio and volume_ratio > 0:
            vol_ma20_approx = volume / volume_ratio
            if vol_ma20_approx < min_avg_volume:
                continue

        score = _score(close, ma20, ma50, ma200, rsi14, volume_ratio)
        candidates.append({
            "ticker": ticker,
            "date": bar_date,
            "close": close,
            "volume": volume,
            "ma20": ma20,
            "ma50": ma50,
            "ma200": ma200,
            "rsi14": rsi14,
            "atr14": atr14,
            "volume_ratio": volume_ratio,
            "score": score,
        })

    candidates.sort(key=lambda x: x["score"], reverse=True)
    return candidates


def _load_recent_bars(ticker: str, n: int = 21) -> list[BarSnap]:
    """Most-recent n bars, index 0 = today, descending."""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT high, close, volume FROM bars "
            "WHERE ticker = ? ORDER BY date DESC LIMIT ?",
            (ticker, n),
        ).fetchall()
    return [BarSnap(high=r[0], close=r[1], volume=r[2]) for r in rows]


# ---------------------------------------------------------------------------
# Public screen() function
# ---------------------------------------------------------------------------

def screen(top_n: int = 20) -> list[dict]:
    """
    Return the top_n scored candidates with setup tags attached.
    Each dict includes: ticker, score, setups (list[str]), and all indicators.
    """
    cfg = rules()
    min_price = cfg.get("min_price", 5.0)
    min_avg_volume = cfg.get("min_avg_volume", 1_000_000)

    candidates = _load_candidates(min_price, min_avg_volume)
    top = candidates[:top_n]

    for c in top:
        recent = _load_recent_bars(c["ticker"])
        c["setups"] = classify_setups(
            close=c["close"],
            ma20=c["ma20"],
            ma50=c["ma50"],
            ma200=c["ma200"],
            rsi14=c["rsi14"],
            volume_ratio=c["volume_ratio"],
            recent_bars=recent,
        )

    return top


# ---------------------------------------------------------------------------
# Watchlist write
# ---------------------------------------------------------------------------

def _preliminary_prices(close: float, atr14: float | None) -> tuple:
    """Rough entry/stop/target based on 2-ATR stop, 2:1 R. Refined in M5 sizing."""
    if atr14 and atr14 > 0:
        stop = round(close - 2 * atr14, 2)
        target = round(close + 4 * atr14, 2)
    else:
        stop = round(close * 0.95, 2)  # 5% fallback
        target = round(close * 1.10, 2)
    return round(close, 2), stop, target


def write_watchlist(candidates: list[dict], regime: str, target_date: str) -> int:
    """
    Replace watchlist rows for target_date with new candidates.
    One row per (ticker, setup_type). Returns total rows written.
    """
    rows = []
    for c in candidates:
        entry, stop, target = _preliminary_prices(c["close"], c.get("atr14"))
        for setup in c["setups"]:
            rows.append((
                target_date, c["ticker"], setup,
                entry, stop, target,
                c["score"], regime,
            ))

    with get_db() as conn:
        conn.execute("DELETE FROM watchlist WHERE date = ?", (target_date,))
        if rows:
            conn.executemany(
                """INSERT INTO watchlist
                   (date, ticker, setup_type, entry_price, stop_price,
                    target_price, score, regime)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                rows,
            )
    return len(rows)


# ---------------------------------------------------------------------------
# CLI pipeline runner
# ---------------------------------------------------------------------------

def _latest_db_regime() -> str | None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT regime FROM regime_history ORDER BY date DESC LIMIT 1"
        ).fetchone()
    return row[0] if row else None


def run_pipeline() -> None:
    cfg = rules()

    # --- Regime ---
    regime_str = _latest_db_regime()
    if regime_str is None:
        print("No regime in DB — running classifier now...")
        from systems.regime import get_current_regime, write_regime
        regime_result = get_current_regime()
        write_regime(regime_result)
        regime_str = regime_result["regime"]

    strategy = get_strategy_for_regime(regime_str)
    allowed = set(strategy["allowed_setups"])
    tomorrow = (date.today() + timedelta(days=1)).isoformat()

    print(f"Regime      : {regime_str.upper()}")
    print(f"Allowed     : {sorted(allowed) or '(none)'}")
    print(f"Watchlist dt: {tomorrow}")
    print()

    if not allowed:
        print(f"No new entries permitted in {regime_str} regime. Watchlist cleared.")
        with get_db() as conn:
            conn.execute("DELETE FROM watchlist WHERE date = ?", (tomorrow,))
        return

    # --- Screen ---
    print("Screening universe...")
    candidates = screen(top_n=cfg.get("max_screener_candidates", 20))
    if not candidates:
        print("No candidates — run `python -m data.ingest` first to populate the DB.")
        return

    # --- Filter by regime-allowed setups ---
    qualified = []
    for c in candidates:
        matched = [s for s in c["setups"] if s in allowed]
        if matched:
            qualified.append({**c, "setups": matched})

    # --- Write watchlist ---
    rows_written = write_watchlist(qualified, regime_str, tomorrow)

    # --- Print ---
    print(f"{'TICKER':<7} {'SCORE':>5}  {'RSI':>5}  {'vs MA50':>7}  {'VR':>5}  SETUPS")
    print("-" * 65)
    seen = set()
    for c in qualified:
        if c["ticker"] in seen:
            continue
        seen.add(c["ticker"])
        vs_ma50 = f"{(c['close']/c['ma50']-1)*100:+.1f}%" if c["ma50"] else "  N/A"
        vr = f"{c['volume_ratio']:.2f}x" if c["volume_ratio"] else "  N/A"
        rsi = f"{c['rsi14']:.1f}" if c["rsi14"] else "  N/A"
        print(f"{c['ticker']:<7} {c['score']:>5.1f}  {rsi:>5}  {vs_ma50:>7}  {vr:>5}  {', '.join(c['setups'])}")

    print()
    print(f"Watchlist: {rows_written} rows written for {tomorrow}  "
          f"({len(qualified)} tickers, {len(candidates) - len(qualified)} filtered by regime)")


if __name__ == "__main__":
    init_db()
    run_id = insert_system_run("systems.screener")
    try:
        run_pipeline()
        finish_system_run(run_id, "success")
    except Exception as exc:
        import traceback
        traceback.print_exc()
        finish_system_run(run_id, "error", str(exc))
        sys.exit(1)

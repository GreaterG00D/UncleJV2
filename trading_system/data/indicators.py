"""
Compute technical indicators from bars already in the DB and write to indicators table.
"""
import pandas as pd
from db.models import get_db


def _compute(df: pd.DataFrame) -> pd.DataFrame:
    """
    Input: DataFrame with columns [date, open, high, low, close, volume], sorted asc.
    Output: same index, columns [date, ma20, ma50, ma200, rsi14, atr14, volume_ratio].
    """
    df = df.copy().sort_values("date").reset_index(drop=True)

    close = df["close"]
    high = df["high"]
    low = df["low"]
    volume = df["volume"]

    out = pd.DataFrame({"date": df["date"]})

    # Moving averages
    out["ma20"] = close.rolling(20, min_periods=20).mean()
    out["ma50"] = close.rolling(50, min_periods=50).mean()
    out["ma200"] = close.rolling(200, min_periods=200).mean()

    # RSI-14 (Wilder smoothing)
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    avg_gain = gain.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    rs = avg_gain / avg_loss
    out["rsi14"] = 100 - (100 / (1 + rs))

    # ATR-14 (Wilder smoothing)
    prev_close = close.shift(1)
    tr = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    out["atr14"] = tr.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()

    # Volume ratio: today's vol vs 20d rolling mean
    vol_ma20 = volume.rolling(20, min_periods=20).mean()
    out["volume_ratio"] = volume / vol_ma20

    return out


def _upsert_indicators(ticker: str, df: pd.DataFrame) -> int:
    rows = [
        (
            ticker,
            row.date,
            _nan(row.ma20),
            _nan(row.ma50),
            _nan(row.ma200),
            _nan(row.rsi14),
            _nan(row.atr14),
            _nan(row.volume_ratio),
        )
        for row in df.itertuples(index=False)
        if not all(
            pd.isna(getattr(row, c))
            for c in ("ma20", "rsi14", "atr14", "volume_ratio")
        )
    ]
    if not rows:
        return 0
    with get_db() as conn:
        conn.executemany(
            """INSERT OR REPLACE INTO indicators
               (ticker, date, ma20, ma50, ma200, rsi14, atr14, volume_ratio)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )
    return len(rows)


def _nan(v):
    """Convert NaN/NaT to None for SQLite."""
    try:
        import math
        if v is None or math.isnan(float(v)):
            return None
    except (TypeError, ValueError):
        return None
    return float(v)


def process_ticker(ticker: str) -> dict:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT date, open, high, low, close, volume FROM bars "
            "WHERE ticker = ? ORDER BY date",
            (ticker,),
        ).fetchall()

    if len(rows) < 20:
        return {"ticker": ticker, "rows": 0, "skipped": True}

    df = pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume"])
    indicators = _compute(df)
    written = _upsert_indicators(ticker, indicators)
    return {"ticker": ticker, "rows": written, "skipped": False}


def run(tickers: list[str]) -> dict:
    total, errors = 0, []
    for ticker in tickers:
        try:
            result = process_ticker(ticker)
            total += result["rows"]
        except Exception as exc:
            errors.append(ticker)
            print(f"  [indicators] ERROR {ticker}: {exc}")
    return {"total_rows": total, "errors": errors}

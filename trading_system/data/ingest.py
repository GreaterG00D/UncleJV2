"""
Daily OHLCV bar ingestion.

Strategy:
  - No data in DB for a ticker → yfinance bulk pull (lookback_days calendar-adjusted)
  - Data exists → Alpaca incremental pull from last stored date + 1

Run:
    python -m data.ingest
    python -m data.ingest --days 300
"""
import argparse
import sys
import time
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import yfinance as yf

# Allow running from repo root or trading_system/
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

from brokers.alpaca_client import AlpacaClient
from config.loader import universe
from data import indicators
from db.models import get_db, init_db, insert_system_run, finish_system_run

# ~300 trading days expressed in calendar days (300 * 365/252 ≈ 434, pad to 450)
_CALENDAR_DAYS_FOR_300_TRADING = 450


def _last_bar_date(ticker: str) -> str | None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT MAX(date) FROM bars WHERE ticker = ?", (ticker,)
        ).fetchone()
    return row[0] if row else None


def _upsert_bars(ticker: str, df: pd.DataFrame) -> int:
    """df must have columns: date, open, high, low, close, volume"""
    if df.empty:
        return 0
    rows = [
        (ticker, row.date, row.open, row.high, row.low, row.close, int(row.volume))
        for row in df.itertuples(index=False)
        if row.close and row.close > 0
    ]
    if not rows:
        return 0
    with get_db() as conn:
        conn.executemany(
            """INSERT OR REPLACE INTO bars (ticker, date, open, high, low, close, volume)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )
    return len(rows)


def _normalize_yf(raw: pd.DataFrame) -> pd.DataFrame:
    """Convert yfinance DataFrame → standard [date, open, high, low, close, volume]."""
    df = raw.copy()
    # Flatten MultiIndex columns produced by yf.download batch mode
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.rename(columns={"Open": "open", "High": "high", "Low": "low",
                             "Close": "close", "Volume": "volume"})
    df = df[["open", "high", "low", "close", "volume"]].copy()
    # Normalize index to YYYY-MM-DD strings, drop time/tz
    df.index = pd.to_datetime(df.index).normalize()
    df["date"] = df.index.strftime("%Y-%m-%d")
    df = df.dropna(subset=["close"]).reset_index(drop=True)
    return df[["date", "open", "high", "low", "close", "volume"]]


def fetch_yfinance(ticker: str, lookback_days: int = _CALENDAR_DAYS_FOR_300_TRADING) -> pd.DataFrame:
    start = date.today() - timedelta(days=lookback_days)
    raw = yf.Ticker(ticker).history(start=start.isoformat(), auto_adjust=True)
    if raw.empty:
        return pd.DataFrame()
    return _normalize_yf(raw)


def fetch_alpaca_incremental(ticker: str, since: str, client: AlpacaClient) -> pd.DataFrame:
    start_dt = datetime.fromisoformat(since).replace(tzinfo=timezone.utc) + timedelta(days=1)
    end_dt = datetime.now(tz=timezone.utc)
    if start_dt >= end_dt:
        return pd.DataFrame()

    response = client.get_bars([ticker], start=start_dt, end=end_dt)
    bars_list = response.data.get(ticker, [])
    if not bars_list:
        return pd.DataFrame()

    rows = [
        {
            "date": b.timestamp.astimezone(timezone.utc).strftime("%Y-%m-%d"),
            "open": float(b.open),
            "high": float(b.high),
            "low": float(b.low),
            "close": float(b.close),
            "volume": int(b.volume),
        }
        for b in bars_list
    ]
    return pd.DataFrame(rows)


def ingest_ticker(ticker: str, client: AlpacaClient, lookback_days: int = _CALENDAR_DAYS_FOR_300_TRADING) -> dict:
    last_date = _last_bar_date(ticker)

    if last_date is None:
        df = fetch_yfinance(ticker, lookback_days)
        source = "yfinance"
    else:
        # Try Alpaca first; fall back to yfinance if subscription or connectivity fails
        try:
            df = fetch_alpaca_incremental(ticker, last_date, client)
            source = "alpaca"
        except Exception:
            df = fetch_yfinance(ticker, lookback_days)
            source = "yfinance(fallback)"

    rows = _upsert_bars(ticker, df)
    return {"ticker": ticker, "rows": rows, "source": source, "error": None}


def run(lookback_days: int = _CALENDAR_DAYS_FOR_300_TRADING) -> None:
    tickers = universe().get("tickers", [])
    if not tickers:
        print("No tickers in universe.yaml — nothing to do.")
        return

    print(f"Ingesting bars for {len(tickers)} tickers...")
    run_id = insert_system_run("data.ingest")
    client = AlpacaClient(paper=True)

    bar_total, ind_total = 0, 0
    bar_errors, ind_errors = [], []

    for i, ticker in enumerate(tickers, 1):
        try:
            result = ingest_ticker(ticker, client, lookback_days)
            bar_total += result["rows"]
            src = result["source"][0].upper()  # Y or A
            print(f"  [{i:02d}/{len(tickers)}] {ticker:<6} {src} +{result['rows']:>4} bars")
        except Exception as exc:
            bar_errors.append(ticker)
            print(f"  [{i:02d}/{len(tickers)}] {ticker:<6} ERROR: {exc}")
        # Be polite to yfinance — brief pause between tickers
        time.sleep(0.3)

    print(f"\nBars: {bar_total} rows written, {len(bar_errors)} errors")
    if bar_errors:
        print(f"  Failed tickers: {bar_errors}")

    print("\nComputing indicators...")
    ind_result = indicators.run(tickers)
    ind_total = ind_result["total_rows"]
    ind_errors = ind_result["errors"]
    print(f"Indicators: {ind_total} rows written, {len(ind_errors)} errors")
    if ind_errors:
        print(f"  Failed tickers: {ind_errors}")

    all_errors = bar_errors + ind_errors
    status = "success" if not all_errors else "partial"
    error_msg = f"bar errors: {bar_errors}; indicator errors: {ind_errors}" if all_errors else None
    finish_system_run(run_id, status, error_msg)

    print(f"\nDone. Status: {status}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Ingest daily bars and compute indicators")
    parser.add_argument("--days", type=int, default=_CALENDAR_DAYS_FOR_300_TRADING,
                        help="Calendar lookback days for initial load (default 450 ≈ 300 trading days)")
    args = parser.parse_args()

    init_db()
    run(lookback_days=args.days)

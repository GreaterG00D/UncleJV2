"""
Milestone 1 smoke test.
Run from the trading_system/ directory with:
    python test_foundation.py
"""
import sys
from pathlib import Path

# Allow running from repo root or trading_system/
sys.path.insert(0, str(Path(__file__).parent))

from dotenv import load_dotenv
load_dotenv()

from db.models import init_db, get_db, DB_PATH
from brokers.alpaca_client import AlpacaClient
from notifications.telegram import send
from config.loader import rules, regime_strategy


def test_db():
    print("\n--- 1. Database ---")
    init_db()
    print(f"  DB initialised at {DB_PATH}")

    with get_db() as conn:
        conn.execute(
            """INSERT INTO system_runs (job_name, status)
               VALUES ('test_foundation', 'success')"""
        )
        row = conn.execute(
            "SELECT * FROM system_runs WHERE job_name = 'test_foundation'"
        ).fetchone()

    print(f"  Row written and read: id={row['id']} job={row['job_name']} status={row['status']}")
    assert row["status"] == "success"
    print("  PASS")


def test_alpaca():
    print("\n--- 2. Alpaca paper account ---")
    client = AlpacaClient(paper=True)
    account = client.get_account()
    equity = float(account.equity)
    print(f"  Account equity: ${equity:,.2f}")
    assert equity > 0
    print("  PASS")


def test_telegram():
    print("\n--- 3. Telegram ---")
    result = send("UncleJV2 Milestone 1 smoke test ✓")
    print(f"  Message sent, message_id={result['result']['message_id']}")
    print("  PASS")


def test_config():
    print("\n--- 4. Config loader ---")
    r = rules()
    rs = regime_strategy()
    print(f"  rules.yaml  → max_positions={r['max_positions']}")
    print(f"  regime_strategy.yaml → regimes: {list(rs.keys())}")
    assert r["max_positions"] == 15
    assert "bull_trend" in rs
    print("  PASS")


if __name__ == "__main__":
    errors = []
    for test in [test_db, test_alpaca, test_telegram, test_config]:
        try:
            test()
        except Exception as exc:
            print(f"  FAIL: {exc}")
            errors.append((test.__name__, exc))

    print("\n" + "=" * 40)
    if errors:
        print(f"FAILED: {len(errors)} test(s)")
        for name, exc in errors:
            print(f"  {name}: {exc}")
        sys.exit(1)
    else:
        print("All tests passed.")

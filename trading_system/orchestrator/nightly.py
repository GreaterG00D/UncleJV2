"""
Nightly pipeline orchestrator.

Runs every step in order:
    1. Kill switch check
    2. Bar + indicator ingest  (data.ingest)
    3. Regime classification   (systems.regime)
    4. Screener + watchlist    (systems.screener)

Each step is timed and logged. If one step fails the pipeline aborts and
records the error in system_runs — it does NOT silently continue with stale
data.

Run:
    python -m orchestrator.nightly
"""

import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import kill_switch
from db.models import init_db, insert_system_run, finish_system_run
from notifications.telegram import send as tg_send


def _step(label: str, fn, *args, **kwargs):
    """Run fn(), print timing, re-raise on failure."""
    print(f"\n[{datetime.now().strftime('%H:%M:%S')}] {label}...")
    t0 = time.time()
    result = fn(*args, **kwargs)
    elapsed = time.time() - t0
    print(f"  done in {elapsed:.1f}s")
    return result


def run() -> None:
    kill_switch.check()

    init_db()
    run_id = insert_system_run("orchestrator.nightly")
    started = datetime.now()

    print(f"\n{'='*52}")
    print(f"  NIGHTLY PIPELINE  —  {started.strftime('%Y-%m-%d %H:%M')}")
    print(f"{'='*52}")

    try:
        # Step 1: Ingest bars + indicators
        from data.ingest import run as ingest_run
        _step("Ingest bars + indicators", ingest_run)

        # Step 2: Regime classifier
        from systems.regime import get_current_regime, write_regime
        regime_result = _step("Regime classifier", get_current_regime)
        write_regime(regime_result)
        regime = regime_result["regime"]
        f = regime_result["features"]
        print(f"  Regime: {regime.upper()}  |  SPY ${f['spy_close']}  "
              f"VIX {f['vix']}  Breadth {f['breadth_pct']}%")

        # Step 3: Screener + watchlist
        from systems.screener import run_pipeline
        _step("Screener + watchlist", run_pipeline)

    except SystemExit:
        finish_system_run(run_id, "halted", "kill switch active")
        raise
    except Exception as exc:
        import traceback
        traceback.print_exc()
        finish_system_run(run_id, "error", str(exc))
        elapsed = (datetime.now() - started).total_seconds()
        try:
            tg_send(f"[NIGHTLY ERROR] {exc}")
        except Exception:
            pass
        print(f"\nPipeline FAILED after {elapsed:.0f}s: {exc}")
        sys.exit(1)

    elapsed = (datetime.now() - started).total_seconds()
    finish_system_run(run_id, "success")

    summary = (
        f"Nightly pipeline complete — {elapsed:.0f}s\n"
        f"Regime: {regime.upper()}  SPY ${f['spy_close']}  VIX {f['vix']}"
    )
    print(f"\n{summary}")
    try:
        tg_send(summary)
    except Exception:
        pass


if __name__ == "__main__":
    run()

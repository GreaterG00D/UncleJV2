"""
UncleJV2 Streamlit dashboard.

Run:
    cd trading_system/
    streamlit run webapp/dashboard.py

All data is read-only from SQLite + Alpaca paper API.
Overview and Open Positions auto-refresh every 30 seconds via st.fragment.
"""

import json
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).parent.parent))

from brokers.alpaca_client import AlpacaClient
from db.models import DB_PATH

# ---------------------------------------------------------------------------
# Page config
# ---------------------------------------------------------------------------

st.set_page_config(
    page_title="UncleJV2",
    page_icon="📈",
    layout="wide",
    initial_sidebar_state="expanded",
)

PAGES = ["Overview", "Open Positions", "Trade History", "Stats", "Today", "System Health"]

# ---------------------------------------------------------------------------
# DB helper — returns a sqlite3 connection for pd.read_sql_query
# ---------------------------------------------------------------------------

import sqlite3

def _conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c


# ---------------------------------------------------------------------------
# Cached data loaders
# ---------------------------------------------------------------------------

@st.cache_resource
def _alpaca() -> AlpacaClient:
    return AlpacaClient(paper=True)


@st.cache_data(ttl=25)
def load_account() -> dict:
    try:
        acct = _alpaca().get_account()
        return {
            "equity":    float(acct.equity),
            "cash":      float(acct.cash),
            "day_pnl":   float(acct.equity) - float(acct.last_equity),
            "buying_power": float(acct.buying_power),
        }
    except Exception as e:
        return {"equity": 0, "cash": 0, "day_pnl": 0, "buying_power": 0, "error": str(e)}


@st.cache_data(ttl=25)
def load_alpaca_positions() -> pd.DataFrame:
    try:
        positions = _alpaca().get_positions()
        if not positions:
            return pd.DataFrame()
        rows = [{
            "ticker":       p.symbol,
            "shares":       float(p.qty),
            "avg_entry":    float(p.avg_entry_price),
            "current":      float(p.current_price),
            "unrealized_$": float(p.unrealized_pl),
            "unrealized_%": float(p.unrealized_plpc) * 100,
            "mkt_value":    float(p.market_value),
        } for p in positions]
        return pd.DataFrame(rows)
    except Exception:
        return pd.DataFrame()


@st.cache_data(ttl=25)
def load_open_trades() -> pd.DataFrame:
    with _conn() as c:
        return pd.read_sql_query(
            "SELECT * FROM trades WHERE exit_date IS NULL ORDER BY entry_date DESC", c
        )


@st.cache_data(ttl=30)
def load_closed_trades() -> pd.DataFrame:
    with _conn() as c:
        return pd.read_sql_query(
            "SELECT * FROM trades WHERE exit_date IS NOT NULL ORDER BY exit_date DESC", c
        )


@st.cache_data(ttl=25)
def load_regime() -> dict:
    with _conn() as c:
        row = c.execute(
            "SELECT date, regime, features_json FROM regime_history ORDER BY date DESC LIMIT 1"
        ).fetchone()
    if not row:
        return {"regime": "unknown", "date": "—", "features": {}}
    return {"regime": row[0], "date": row[1],
            "features": json.loads(row[2]) if row[2] else {}}


@st.cache_data(ttl=25)
def load_watchlist(for_date: str | None = None) -> pd.DataFrame:
    query = "SELECT * FROM watchlist"
    params: list = []
    if for_date:
        query += " WHERE date = ?"
        params.append(for_date)
    else:
        query += " WHERE date = (SELECT MAX(date) FROM watchlist)"
    query += " ORDER BY score DESC"
    with _conn() as c:
        return pd.read_sql_query(query, c, params=params)


@st.cache_data(ttl=25)
def load_orders(for_date: str | None = None) -> pd.DataFrame:
    if for_date:
        query = "SELECT * FROM orders WHERE DATE(submitted_at) = ? ORDER BY submitted_at DESC"
        params = [for_date]
    else:
        query = "SELECT * FROM orders ORDER BY submitted_at DESC LIMIT 100"
        params = []
    with _conn() as c:
        return pd.read_sql_query(query, c, params=params)


@st.cache_data(ttl=25)
def load_blocked(for_date: str | None = None) -> pd.DataFrame:
    if for_date:
        query = "SELECT * FROM blocked_trades WHERE DATE(attempted_at) = ? ORDER BY attempted_at DESC"
        params = [for_date]
    else:
        query = "SELECT * FROM blocked_trades ORDER BY attempted_at DESC LIMIT 50"
        params = []
    with _conn() as c:
        return pd.read_sql_query(query, c, params=params)


@st.cache_data(ttl=25)
def load_system_runs() -> pd.DataFrame:
    with _conn() as c:
        return pd.read_sql_query(
            "SELECT * FROM system_runs ORDER BY started_at DESC LIMIT 200", c
        )


@st.cache_data(ttl=60)
def load_regime_history(days: int = 30) -> pd.DataFrame:
    since = (date.today() - timedelta(days=days)).isoformat()
    with _conn() as c:
        return pd.read_sql_query(
            "SELECT date, regime, features_json FROM regime_history "
            "WHERE date >= ? ORDER BY date DESC",
            c, params=[since],
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

REGIME_COLOR = {
    "bull_trend":    "#2ecc71",
    "bull_pullback": "#f1c40f",
    "chop":          "#e67e22",
    "bear":          "#e74c3c",
    "crisis":        "#8e44ad",
    "unknown":       "#95a5a6",
}

def regime_badge(regime: str) -> str:
    color = REGIME_COLOR.get(regime, "#95a5a6")
    return f'<span style="background:{color};color:#fff;padding:2px 10px;border-radius:8px;font-weight:bold">{regime.upper()}</span>'


def _fmt_pnl(v):
    if pd.isna(v):
        return "—"
    color = "green" if v >= 0 else "red"
    return f'<span style="color:{color}">${v:+,.2f}</span>'


def _calc_stats(df: pd.DataFrame) -> dict:
    if df.empty:
        return {}
    wins   = df[df["pnl"] > 0]
    losses = df[df["pnl"] <= 0]
    gross_profit = wins["pnl"].sum()
    gross_loss   = abs(losses["pnl"].sum())
    cum = df.sort_values("exit_date")["pnl"].cumsum()
    dd  = (cum - cum.cummax()).min()
    return {
        "total":          len(df),
        "win_rate":       len(wins) / len(df) * 100,
        "avg_win":        wins["pnl"].mean()   if len(wins)   else 0,
        "avg_loss":       losses["pnl"].mean() if len(losses) else 0,
        "profit_factor":  gross_profit / gross_loss if gross_loss else float("inf"),
        "expectancy":     df["pnl"].mean(),
        "total_pnl":      df["pnl"].sum(),
        "max_drawdown":   dd,
        "avg_r":          df["r_multiple"].mean() if "r_multiple" in df else 0,
    }


def _merge_positions(alpaca_df: pd.DataFrame, db_df: pd.DataFrame) -> pd.DataFrame:
    """Merge Alpaca live prices with DB trade records."""
    if alpaca_df.empty:
        return pd.DataFrame()
    if db_df.empty:
        merged = alpaca_df.copy()
        merged["stop_loss"] = None
        merged["target"]    = None
        merged["hold_days"] = 0
        merged["r_multiple"] = None
        merged["setup_type"] = "—"
        return merged

    db = db_df[["ticker", "stop_loss", "target", "entry_date",
                "hold_days", "setup_type", "entry_price"]].copy()
    merged = alpaca_df.merge(db, on="ticker", how="left")
    # Compute R-multiple from live data
    def _r(row):
        if pd.isna(row.get("stop_loss")) or pd.isna(row.get("entry_price")):
            return None
        r = row["entry_price"] - row["stop_loss"]
        return (row["current"] - row["entry_price"]) / r if r > 0 else None
    merged["r_multiple"] = merged.apply(_r, axis=1)
    return merged


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

def page_overview():
    st.title("Overview")

    @st.fragment(run_every="30s")
    def live_overview():
        acct    = load_account()
        regime  = load_regime()
        reg_str = regime.get("regime", "unknown")
        f       = regime.get("features", {})

        col1, col2, col3, col4 = st.columns(4)
        col1.metric("Equity",     f"${acct['equity']:,.2f}")
        col2.metric("Day P&L",    f"${acct['day_pnl']:+,.2f}",
                    delta_color="normal")
        col3.metric("Buying Power", f"${acct['buying_power']:,.0f}")
        col4.metric("Cash",       f"${acct['cash']:,.2f}")

        st.markdown("---")
        col_r, col_spy, col_vix, col_br = st.columns(4)
        col_r.markdown(f"**Regime**<br>{regime_badge(reg_str)} as of {regime.get('date','—')}",
                       unsafe_allow_html=True)
        if f:
            col_spy.metric("SPY",  f"${f.get('spy_close','—')}",
                           f"{f.get('spy_vs_ma200_pct', 0):+.1f}% vs MA200")
            col_vix.metric("VIX",  f"{f.get('vix','—')}")
            col_br.metric("Breadth", f"{f.get('breadth_pct','—')}%",
                          help="% of universe above MA50")

        if "error" in acct:
            st.warning(f"Alpaca API: {acct['error']}")

        st.caption(f"Last refreshed: {datetime.now().strftime('%H:%M:%S')}")

    live_overview()

    # Open positions summary
    st.subheader("Open Positions")
    ap = load_alpaca_positions()
    db = load_open_trades()
    merged = _merge_positions(ap, db)
    if merged.empty:
        st.info("No open positions.")
    else:
        cols = ["ticker", "shares", "avg_entry", "current",
                "unrealized_$", "unrealized_%", "stop_loss", "r_multiple"]
        cols = [c for c in cols if c in merged.columns]
        st.dataframe(
            merged[cols].style
                .format({"avg_entry": "${:.2f}", "current": "${:.2f}",
                         "unrealized_$": "${:+,.2f}", "unrealized_%": "{:+.2f}%",
                         "stop_loss": "${:.2f}", "r_multiple": "{:.2f}R",
                         "shares": "{:.0f}"}, na_rep="—")
                .applymap(lambda v: "color: green" if isinstance(v, (int, float)) and v > 0
                          else ("color: red" if isinstance(v, (int, float)) and v < 0 else ""),
                          subset=["unrealized_$"]),
            use_container_width=True, hide_index=True,
        )


def page_open_positions():
    st.title("Open Positions")

    @st.fragment(run_every="30s")
    def live_positions():
        ap     = load_alpaca_positions()
        db     = load_open_trades()
        merged = _merge_positions(ap, db)

        if merged.empty:
            st.info("No open positions.")
            st.caption(f"Refreshed: {datetime.now().strftime('%H:%M:%S')}")
            return

        display_cols = {
            "ticker":       "Ticker",
            "shares":       "Shares",
            "avg_entry":    "Entry $",
            "current":      "Price $",
            "unrealized_$": "Unr. P&L",
            "unrealized_%": "Unr. %",
            "stop_loss":    "Stop $",
            "target":       "Target $",
            "r_multiple":   "R",
            "hold_days":    "Days",
            "setup_type":   "Setup",
        }
        avail = {k: v for k, v in display_cols.items() if k in merged.columns}
        view  = merged[list(avail.keys())].rename(columns=avail)

        st.dataframe(
            view.style.format({
                "Entry $":   "${:.2f}",
                "Price $":   "${:.2f}",
                "Unr. P&L":  "${:+,.2f}",
                "Unr. %":    "{:+.2f}%",
                "Stop $":    "${:.2f}",
                "Target $":  "${:.2f}",
                "R":         "{:.2f}x",
                "Shares":    "{:.0f}",
            }, na_rep="—"),
            use_container_width=True, hide_index=True,
        )
        st.caption(f"Refreshed: {datetime.now().strftime('%H:%M:%S')}")

    live_positions()


def page_trade_history():
    st.title("Trade History")
    df = load_closed_trades()

    if df.empty:
        st.info("No closed trades yet. Trades will appear here once positions are closed.")
        return

    # Filters
    col1, col2, col3 = st.columns(3)
    setups  = ["All"] + sorted(df["setup_type"].dropna().unique().tolist())
    regimes = ["All"] + sorted(df["regime_at_entry"].dropna().unique().tolist())
    setup_f  = col1.selectbox("Setup",  setups)
    regime_f = col2.selectbox("Regime", regimes)
    days_f   = col3.slider("Last N days", 7, 365, 90)

    mask = pd.Series([True] * len(df))
    if setup_f  != "All": mask &= df["setup_type"]    == setup_f
    if regime_f != "All": mask &= df["regime_at_entry"] == regime_f
    cutoff = (date.today() - timedelta(days=days_f)).isoformat()
    mask &= df["exit_date"] >= cutoff
    filtered = df[mask].copy()

    if filtered.empty:
        st.info("No trades match filters.")
        return

    cols = ["ticker", "setup_type", "entry_date", "exit_date", "entry_price",
            "exit_price", "shares", "pnl", "pnl_pct", "r_multiple",
            "hold_days", "exit_reason"]
    cols = [c for c in cols if c in filtered.columns]
    st.dataframe(
        filtered[cols].style.format({
            "entry_price": "${:.2f}", "exit_price": "${:.2f}",
            "pnl": "${:+,.2f}", "pnl_pct": "{:+.2f}%",
            "r_multiple": "{:.2f}x", "shares": "{:.0f}",
        }, na_rep="—"),
        use_container_width=True, hide_index=True,
    )
    st.caption(f"{len(filtered)} trades shown")


def page_stats():
    st.title("Stats")
    df = load_closed_trades()

    if df.empty:
        st.info("No closed trades yet — stats will populate as trades close.")
        return

    s = _calc_stats(df)

    # Metric row
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Total Trades",   s["total"])
    c2.metric("Win Rate",       f"{s['win_rate']:.1f}%")
    c3.metric("Total P&L",      f"${s['total_pnl']:+,.2f}")
    c4.metric("Max Drawdown",   f"${s['max_drawdown']:,.2f}")

    c5, c6, c7, c8 = st.columns(4)
    c5.metric("Avg Win",        f"${s['avg_win']:+,.2f}")
    c6.metric("Avg Loss",       f"${s['avg_loss']:+,.2f}")
    c7.metric("Profit Factor",
              f"{s['profit_factor']:.2f}" if s["profit_factor"] != float("inf") else "∞")
    c8.metric("Expectancy",     f"${s['expectancy']:+,.2f}")

    st.divider()

    # P&L curve
    st.subheader("Cumulative P&L")
    pnl_curve = (
        df.sort_values("exit_date")[["exit_date", "pnl"]]
        .assign(cum_pnl=lambda x: x["pnl"].cumsum())
        .set_index("exit_date")
    )
    st.line_chart(pnl_curve["cum_pnl"])

    col_l, col_r = st.columns(2)

    # By setup type
    with col_l:
        st.subheader("P&L by Setup")
        if "setup_type" in df.columns:
            by_setup = (
                df.groupby("setup_type")
                .agg(trades=("pnl", "count"), total_pnl=("pnl", "sum"),
                     win_rate=("pnl", lambda x: (x > 0).mean() * 100))
                .reset_index()
            )
            st.dataframe(by_setup.style.format(
                {"total_pnl": "${:+,.2f}", "win_rate": "{:.1f}%"}
            ), use_container_width=True, hide_index=True)

    # By regime
    with col_r:
        st.subheader("P&L by Regime at Entry")
        if "regime_at_entry" in df.columns:
            by_regime = (
                df.groupby("regime_at_entry")
                .agg(trades=("pnl", "count"), total_pnl=("pnl", "sum"),
                     win_rate=("pnl", lambda x: (x > 0).mean() * 100))
                .reset_index()
            )
            st.dataframe(by_regime.style.format(
                {"total_pnl": "${:+,.2f}", "win_rate": "{:.1f}%"}
            ), use_container_width=True, hide_index=True)

    # R-multiple distribution
    if "r_multiple" in df.columns and df["r_multiple"].notna().any():
        st.subheader("R-Multiple Distribution")
        r_vals = df["r_multiple"].dropna()
        hist_df = pd.DataFrame({"R-Multiple": r_vals})
        st.bar_chart(hist_df["R-Multiple"].value_counts(bins=20).sort_index())


def page_today():
    st.title("Today")
    today = date.today().isoformat()

    # Watchlist
    st.subheader("Watchlist")
    wl = load_watchlist()
    if wl.empty:
        st.info("No watchlist. Run `python -m orchestrator.nightly` to generate one.")
    else:
        wl_date = wl["date"].iloc[0] if not wl.empty else "—"
        st.caption(f"Prepared for: {wl_date}")
        cols = ["ticker", "setup_type", "score", "entry_price",
                "stop_price", "target_price", "regime"]
        cols = [c for c in cols if c in wl.columns]
        st.dataframe(
            wl[cols].style.format({
                "entry_price":  "${:.2f}",
                "stop_price":   "${:.2f}",
                "target_price": "${:.2f}",
                "score":        "{:.1f}",
            }, na_rep="—"),
            use_container_width=True, hide_index=True,
        )

    st.divider()

    col_l, col_r = st.columns(2)

    # Orders
    with col_l:
        st.subheader("Orders")
        orders = load_orders(for_date=today)
        if orders.empty:
            st.info("No orders today.")
        else:
            cols = ["ticker", "side", "qty", "order_type",
                    "limit_price", "stop_price", "status",
                    "alpaca_order_id", "submitted_at"]
            cols = [c for c in cols if c in orders.columns]
            st.dataframe(orders[cols], use_container_width=True, hide_index=True)

    # Blocked trades
    with col_r:
        st.subheader("Blocked Trades")
        blocked = load_blocked(for_date=today)
        if blocked.empty:
            st.info("No blocked trades today.")
        else:
            cols = ["ticker", "rule_name", "rule_details",
                    "proposed_size", "proposed_stop", "attempted_at"]
            cols = [c for c in cols if c in blocked.columns]
            st.dataframe(blocked[cols], use_container_width=True, hide_index=True)


def page_system_health():
    st.title("System Health")

    # Kill switch
    halt_file = Path("/var/lock/trading_halt")
    if halt_file.exists():
        st.error("🛑 KILL SWITCH ACTIVE — trading is halted.")
    else:
        st.success("✅ Kill switch: clear")

    st.divider()

    # Last run per job
    st.subheader("Job Status")
    runs = load_system_runs()
    if not runs.empty:
        latest = (
            runs.sort_values("started_at", ascending=False)
            .groupby("job_name", as_index=False)
            .first()
            .sort_values("started_at", ascending=False)
        )
        def _status_color(s):
            colors = {
                "success": "background-color: #d4edda",
                "dry_run": "background-color: #d1ecf1",
                "partial": "background-color: #fff3cd",
                "error":   "background-color: #f8d7da",
                "halted":  "background-color: #f8d7da",
            }
            return [colors.get(v, "") for v in s]

        cols = ["job_name", "started_at", "finished_at", "status", "error_message"]
        cols = [c for c in cols if c in latest.columns]
        st.dataframe(
            latest[cols].style.apply(_status_color, subset=["status"]),
            use_container_width=True, hide_index=True,
        )

    st.divider()

    # Regime history
    st.subheader("Regime History (last 30 days)")
    rh = load_regime_history(30)
    if rh.empty:
        st.info("No regime history. Run `python -m systems.regime` to record today's regime.")
    else:
        def _color_regime(val):
            return f"background-color: {REGIME_COLOR.get(val, '#fff')}; color: #fff"

        display = rh[["date", "regime"]].copy()
        # Extract SPY/VIX from features_json
        def _parse(row):
            try:
                f = json.loads(row) if row else {}
                return pd.Series({
                    "SPY":     f.get("spy_close"),
                    "MA200":   f.get("spy_ma200"),
                    "VIX":     f.get("vix"),
                    "Breadth": f.get("breadth_pct"),
                })
            except Exception:
                return pd.Series({"SPY": None, "MA200": None, "VIX": None, "Breadth": None})

        extras = rh["features_json"].apply(_parse)
        display = pd.concat([display, extras], axis=1)
        st.dataframe(
            display.style
                .applymap(_color_regime, subset=["regime"])
                .format({"SPY": "${:.2f}", "MA200": "${:.2f}",
                         "VIX": "{:.2f}", "Breadth": "{:.1f}%"}, na_rep="—"),
            use_container_width=True, hide_index=True,
        )

    st.divider()

    # Recent run log
    st.subheader("Recent Run Log")
    runs_all = load_system_runs()
    if not runs_all.empty:
        cols = ["job_name", "started_at", "finished_at", "status", "error_message"]
        cols = [c for c in cols if c in runs_all.columns]
        st.dataframe(runs_all[cols].head(50), use_container_width=True, hide_index=True)


# ---------------------------------------------------------------------------
# Navigation
# ---------------------------------------------------------------------------

with st.sidebar:
    st.markdown("## 📈 UncleJV2")
    page = st.radio("", PAGES, label_visibility="collapsed")
    st.divider()

    # Quick regime badge in sidebar
    try:
        reg = load_regime()
        r   = reg.get("regime", "unknown")
        st.markdown(regime_badge(r), unsafe_allow_html=True)
        st.caption(f"as of {reg.get('date', '—')}")
    except Exception:
        pass

    st.divider()
    if st.button("🔄 Refresh all caches"):
        st.cache_data.clear()
        st.rerun()

    st.caption("Paper mode  |  DRY-RUN")

# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------

if   page == "Overview":       page_overview()
elif page == "Open Positions":  page_open_positions()
elif page == "Trade History":   page_trade_history()
elif page == "Stats":           page_stats()
elif page == "Today":           page_today()
elif page == "System Health":   page_system_health()

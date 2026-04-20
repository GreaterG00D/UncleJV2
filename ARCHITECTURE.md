# Automated Stock Trading System — Architecture Spec
## Product
Automated stock trading system that runs on GCP, executes trades through Alpaca,
and provides a web dashboard to view positions, trades, and stats. No LLM.
No AI. Pure rule-based quantitative automation.
## Principles
- All trade decisions are made by deterministic code — no LLM in the decision loop.
- Every component must be backtestable and reproducible.
- Kill switch must work at every layer.
- Paper trading first. 30 days minimum before any live capital.
- Dry-run mode on every orchestrator before live execution.
## Stack
- Cloud: GCP single VM (e2-micro for free tier, us-central1)
- Language: Python 3.11+
- Database: SQLite (single-user, file-based)
- Broker: Alpaca (paper and live)
- Market data: Alpaca IEX free tier + yfinance for historical/backtest
- Scheduler: cron + systemd on the VM
- Web app: Streamlit, accessed via SSH tunnel
- Alerts: Telegram bot
- Code hosting: GitHub
- Backups: git push SQLite file to private repo nightly
## File Structure
trading_system/
├── config/
│ ├── rules.yaml
│ ├── regime_strategy.yaml
│ └── universe.yaml
├── data/
│ └── ingest.py
├── brokers/
│ └── alpaca_client.py
├── systems/
│ ├── gating.py
│ ├── screener.py
│ ├── setup_classifier.py
│ ├── regime.py
│ ├── sizing.py
│ └── exits.py
├── orchestrator/
│ ├── nightly.py
│ ├── market_open.py
│ └── market_monitor.py
├── db/
│ ├── schema.sql
│ └── models.py
├── webapp/
│ └── dashboard.py
├── backtest/
│ └── engine.py
├── notifications/
│ └── telegram.py
├── kill_switch.py
├── .env.example
├── requirements.txt
└── ARCHITECTURE.md
## Database Schema (SQLite)
watchlist: id, date, ticker, setup_type, entry_price, stop_price, target_price,
           score, regime, created_at
orders: id, ticker, side, qty, order_type, limit_price, stop_price, status,
        rejection_reason, alpaca_order_id, submitted_at, filled_at
trades: id, ticker, entry_date, exit_date, entry_price, exit_price, shares,
        stop_loss, target, setup_type, regime_at_entry, pnl, pnl_pct, r_multiple,
        hold_days, exit_reason
blocked_trades: id, ticker, attempted_at, rule_name, rule_details,
                proposed_size, proposed_stop
system_runs: id, job_name, started_at, finished_at, status, error_message
regime_history: id, date, regime, features_json
bars: id, ticker, date, open, high, low, close, volume
      (indexed on ticker + date)
indicators: id, ticker, date, ma20, ma50, ma200, rsi14, atr14, volume_ratio
            (indexed on ticker + date)
## Config Files
### rules.yaml
max_positions: 15
max_position_pct: 0.10
max_sector_exposure: 0.30
max_risk_per_trade: 0.01
max_portfolio_heat: 0.06
min_avg_volume: 1000000
min_price: 5.00
blocked_if_earnings_within_days: 5
require_stop_loss: true
### regime_strategy.yaml
bull_trend:
  allowed_setups: [trend_pullback, breakout, base_breakout]
  size_multiplier: 1.0
bull_pullback:
  allowed_setups: [mean_reversion, trend_pullback]
  size_multiplier: 0.7
chop:
  allowed_setups: [mean_reversion]
  size_multiplier: 0.5
bear:
  allowed_setups: []
  size_multiplier: 0.0
crisis:
  allowed_setups: []
  size_multiplier: 0.0
  flatten_book: true
## Setup Types
- trend_pullback: uptrend intact, price pulled to 20 or 50 MA
- breakout: price breaking above N-day high on volume
- mean_reversion: oversold (RSI < 30) in uptrend
- base_breakout: consolidation of 20+ days, volume expansion
## Regime Classifier (deterministic rules)
- bull_trend: SPY > 200MA AND SPY > 50MA AND breadth > 60%
- bull_pullback: SPY > 200MA AND SPY < 50MA
- chop: SPY near 200MA, breadth 40-60%
- bear: SPY < 200MA AND breadth < 40%
- crisis: VIX > 30 AND SPY < 200MA
## Build Order (Milestones)
1. Foundation: project skeleton, DB schema, Alpaca client, config loading, Telegram
2. Data ingestion: daily bars, indicators, universe management
3. Regime classifier: SPY/VIX rules, writes to regime_history
4. Screener + Setup classifier: ranked watchlist with setup tags
5. Gating + Sizing: rule engine + fixed-fractional risk math
6. Market open orchestrator: reads watchlist, submits bracket orders (DRY-RUN first)
7. Market monitor + exits: trailing stops, time stops, regime exits
8. Web app: Streamlit dashboard
9. Deploy to GCP e2-micro
10. Backtester (runs locally, not on the tiny VM)
## Operating Rules
1. Every system runs in DRY-RUN for minimum 30 days before live.
2. Kill switch: /var/lock/trading_halt file — every orchestrator checks it first.
3. All orders logged regardless of source.
4. Position size caps override all other logic.
5. Regime classifier gates all new entries.
6. Weekly review of trades log is mandatory.

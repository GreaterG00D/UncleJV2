CREATE TABLE IF NOT EXISTS watchlist (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    date        TEXT NOT NULL,
    ticker      TEXT NOT NULL,
    setup_type  TEXT NOT NULL,
    entry_price REAL,
    stop_price  REAL,
    target_price REAL,
    score       REAL,
    regime      TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS orders (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker           TEXT NOT NULL,
    side             TEXT NOT NULL,
    qty              REAL NOT NULL,
    order_type       TEXT NOT NULL,
    limit_price      REAL,
    stop_price       REAL,
    status           TEXT NOT NULL,
    rejection_reason TEXT,
    alpaca_order_id  TEXT,
    submitted_at     TEXT,
    filled_at        TEXT
);

CREATE TABLE IF NOT EXISTS trades (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker           TEXT NOT NULL,
    entry_date       TEXT NOT NULL,
    exit_date        TEXT,
    entry_price      REAL NOT NULL,
    exit_price       REAL,
    shares           REAL NOT NULL,
    stop_loss        REAL,
    target           REAL,
    setup_type       TEXT,
    regime_at_entry  TEXT,
    pnl              REAL,
    pnl_pct          REAL,
    r_multiple       REAL,
    hold_days        INTEGER,
    exit_reason      TEXT
);

CREATE TABLE IF NOT EXISTS blocked_trades (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker        TEXT NOT NULL,
    attempted_at  TEXT NOT NULL DEFAULT (datetime('now')),
    rule_name     TEXT NOT NULL,
    rule_details  TEXT,
    proposed_size REAL,
    proposed_stop REAL
);

CREATE TABLE IF NOT EXISTS system_runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    job_name      TEXT NOT NULL,
    started_at    TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at   TEXT,
    status        TEXT NOT NULL,
    error_message TEXT
);

CREATE TABLE IF NOT EXISTS regime_history (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    date          TEXT NOT NULL UNIQUE,
    regime        TEXT NOT NULL,
    features_json TEXT
);

CREATE TABLE IF NOT EXISTS bars (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL,
    date   TEXT NOT NULL,
    open   REAL,
    high   REAL,
    low    REAL,
    close  REAL,
    volume INTEGER,
    UNIQUE (ticker, date)
);

CREATE INDEX IF NOT EXISTS idx_bars_ticker_date ON bars (ticker, date);

CREATE TABLE IF NOT EXISTS indicators (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker       TEXT NOT NULL,
    date         TEXT NOT NULL,
    ma20         REAL,
    ma50         REAL,
    ma200        REAL,
    rsi14        REAL,
    atr14        REAL,
    volume_ratio REAL,
    UNIQUE (ticker, date)
);

CREATE INDEX IF NOT EXISTS idx_indicators_ticker_date ON indicators (ticker, date);

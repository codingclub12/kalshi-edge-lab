"""SQLite store for the markets lab. Lives under data/ (gitignored), separate from the
Phase 0 combo log so the two never interfere."""

import sqlite3
from pathlib import Path

DEFAULT_PATH = "data/markets_lab.sqlite"

SCHEMA = """
-- Prediction-market contracts (read-only public market data).
CREATE TABLE IF NOT EXISTS pm_markets (
    ticker TEXT PRIMARY KEY,
    event_ticker TEXT NOT NULL,
    series_ticker TEXT NOT NULL,
    title TEXT,
    yes_sub_title TEXT,
    status TEXT,
    result TEXT,
    open_time TEXT,
    close_time TEXT,
    yes_bid REAL,
    yes_ask REAL,
    no_bid REAL,
    no_ask REAL,
    last_price REAL,
    volume REAL,
    fetched_at TEXT NOT NULL
);

-- Price of a market at a fixed time before close (for calibration).
CREATE TABLE IF NOT EXISTS pm_snapshots (
    ticker TEXT NOT NULL REFERENCES pm_markets(ticker),
    hours_before_close REAL NOT NULL,
    ts INTEGER NOT NULL,
    yes_bid REAL,
    yes_ask REAL,
    PRIMARY KEY (ticker, hours_before_close)
);

-- Live order book snapshots (top of book and depth near it).
CREATE TABLE IF NOT EXISTS pm_orderbooks (
    ticker TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    best_yes_bid REAL,
    best_no_bid REAL,
    yes_depth_5c REAL,
    no_depth_5c REAL,
    PRIMARY KEY (ticker, fetched_at)
);

-- Sportsbook lines from an aggregator, one row per book per outcome per pull.
CREATE TABLE IF NOT EXISTS odds_lines (
    pulled_at TEXT NOT NULL,
    sport TEXT NOT NULL,
    event_id TEXT NOT NULL,
    commence_time TEXT NOT NULL,
    home_team TEXT NOT NULL,
    away_team TEXT NOT NULL,
    book TEXT NOT NULL,
    book_update TEXT,
    outcome TEXT NOT NULL,
    american INTEGER NOT NULL,
    PRIMARY KEY (pulled_at, event_id, book, outcome)
);

CREATE TABLE IF NOT EXISTS nhl_games (
    game_id INTEGER PRIMARY KEY,
    season INTEGER NOT NULL,
    game_type INTEGER NOT NULL,
    game_date TEXT NOT NULL,
    start_utc TEXT,
    away TEXT NOT NULL,
    home TEXT NOT NULL,
    away_score INTEGER,
    home_score INTEGER,
    last_period TEXT,
    state TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stock_prices (
    symbol TEXT NOT NULL,
    date TEXT NOT NULL,
    adj_close REAL NOT NULL,
    PRIMARY KEY (symbol, date)
);

-- Flagged price gaps, one row per side per run.
CREATE TABLE IF NOT EXISTS gaps (
    id INTEGER PRIMARY KEY,
    run_at TEXT NOT NULL,
    league TEXT NOT NULL,
    game_date TEXT NOT NULL,
    game TEXT NOT NULL,
    team TEXT NOT NULL,
    pm_ticker TEXT,
    pm_ask REAL,
    pm_fee REAL,
    book_fair REAL,
    n_books INTEGER,
    model_prob REAL,
    edge_vs_books REAL,
    edge_vs_model REAL,
    flagged INTEGER NOT NULL
);

-- Paper trades: what a model would have done. Nothing here is ever sent anywhere.
CREATE TABLE IF NOT EXISTS paper_trades (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    model TEXT NOT NULL,
    instrument TEXT NOT NULL,
    side TEXT NOT NULL,
    entry_price REAL NOT NULL,
    fee REAL NOT NULL DEFAULT 0,
    fair_prob REAL,
    units REAL NOT NULL DEFAULT 1,
    note TEXT,
    settled_at TEXT,
    outcome REAL,
    pnl REAL,
    UNIQUE (model, instrument, side, created_at)
);
"""


def connect(path: str | Path = DEFAULT_PATH) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=120)
    conn.row_factory = sqlite3.Row
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    return conn

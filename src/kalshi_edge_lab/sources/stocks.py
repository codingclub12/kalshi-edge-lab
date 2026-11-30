"""Free daily stock and ETF prices via yfinance (Yahoo Finance public chart data).

Yahoo data is free but unofficial and meant for personal research; it can change or
rate-limit without notice. Stooq was the planned backup, but it now answers scripts with a
browser-verification page, so it is not used (this project does not get around bot checks).
"""

import sqlite3

DEFAULT_UNIVERSE = [
    "SPY",  # benchmark
    "XLB", "XLE", "XLF", "XLI", "XLK", "XLP", "XLU", "XLV", "XLY",  # sector SPDRs, since 1998
    "TLT", "GLD",  # bonds and gold
]  # fmt: skip


def download(symbols: list[str], start: str = "2004-01-01"):
    import yfinance as yf  # lazy: tests never touch the network

    df = yf.download(
        symbols, start=start, auto_adjust=True, progress=False, group_by="column", threads=False
    )
    close = df["Close"]
    return close.dropna(how="all")


def save_prices(conn: sqlite3.Connection, close) -> int:
    rows = [
        (str(sym), d.strftime("%Y-%m-%d"), float(v))
        for sym in close.columns
        for d, v in close[sym].dropna().items()
    ]
    conn.executemany("INSERT OR REPLACE INTO stock_prices VALUES (?,?,?)", rows)
    conn.commit()
    return len(rows)


def load_prices(conn: sqlite3.Connection, symbols: list[str] | None = None):
    import pandas as pd

    df = pd.read_sql_query(
        "SELECT symbol, date, adj_close FROM stock_prices", conn, parse_dates=["date"]
    )
    if symbols:
        df = df[df.symbol.isin(symbols)]
    return df.pivot(index="date", columns="symbol", values="adj_close").sort_index()

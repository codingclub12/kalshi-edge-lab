"""Kalshi public market data: markets, events, order books and price history.

Read-only and unauthenticated. This module has no credentials, no signing and no
order, portfolio or account endpoints. `_get` refuses any path outside the public
market-data prefixes, and a test checks that.
"""

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from ..http import HttpError, get_json

BASE = "https://api.elections.kalshi.com/trade-api/v2"
PUBLIC_PREFIXES = ("/markets", "/events", "/series", "/historical")
BLOCKED_WORDS = ("portfolio", "order", "fills", "balance", "positions", "rfq", "quote")

# Kalshi team codes that differ from NHL API abbreviations.
NHL_CODE_FIX = {"LA": "LAK", "NJ": "NJD", "SJ": "SJS", "TB": "TBL"}


def _get(path: str, params: dict | None = None, **kw) -> dict:
    lowered = path.lower().split("?")[0]
    if not lowered.startswith(PUBLIC_PREFIXES) or any(
        w in lowered.replace("orderbook", "") for w in BLOCKED_WORDS
    ):
        raise ValueError(f"refusing non-public path {path!r}")
    return get_json(BASE + path, params=params, delay_s=0.06, **kw)


def _f(x) -> float | None:
    if x in (None, ""):
        return None
    return float(x)


def list_markets(
    series: str, status: str | None = None, limit_pages: int = 20, historical: bool = False
) -> list[dict]:
    """Markets in a series. `historical=True` reads the archive of markets settled before
    the exchange's historical cutoff (older than roughly two months)."""
    out, cursor = [], ""
    for _ in range(limit_pages):
        params = {"series_ticker": series, "limit": 1000}
        if status:
            params["status"] = status
        if cursor:
            params["cursor"] = cursor
        page = _get("/historical/markets" if historical else "/markets", params)
        out += page.get("markets", [])
        cursor = page.get("cursor")
        if not cursor:
            break
    return out


def orderbook(ticker: str) -> dict:
    return _get(f"/markets/{ticker}/orderbook")


def candles(series: str, ticker: str, start_ts: int, end_ts: int, period: int = 60, **kw):
    return _get(
        f"/series/{series}/markets/{ticker}/candlesticks",
        {"start_ts": start_ts, "end_ts": end_ts, "period_interval": period},
        **kw,
    ).get("candlesticks", [])


def market_row(m: dict, series: str) -> dict:
    return {
        "ticker": m["ticker"],
        "event_ticker": m["event_ticker"],
        "series_ticker": series,
        "title": m.get("title"),
        "yes_sub_title": m.get("yes_sub_title"),
        "status": m.get("status"),
        "result": m.get("result") or None,
        "open_time": m.get("open_time"),
        "close_time": m.get("close_time"),
        "yes_bid": _f(m.get("yes_bid_dollars")),
        "yes_ask": _f(m.get("yes_ask_dollars")),
        "no_bid": _f(m.get("no_bid_dollars")),
        "no_ask": _f(m.get("no_ask_dollars")),
        "last_price": _f(m.get("last_price_dollars")),
        "volume": _f(m.get("volume_fp")),
        "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }


def save_markets(conn: sqlite3.Connection, rows: list[dict]) -> int:
    if not rows:
        return 0
    cols = list(rows[0])
    conn.executemany(
        f"INSERT OR REPLACE INTO pm_markets ({','.join(cols)})"
        f" VALUES ({','.join('?' * len(cols))})",
        [tuple(r[c] for c in cols) for r in rows],
    )
    conn.commit()
    return len(rows)


def book_summary(book: dict) -> dict:
    """Best bids and depth within 5 cents of them. Asks are implied: yes ask = 1 - best no bid."""
    ob = book.get("orderbook_fp") or {}

    def side(levels):
        lv = [(float(p), float(q)) for p, q in (levels or [])]
        if not lv:
            return None, 0.0
        best = max(p for p, _ in lv)
        return best, sum(q for p, q in lv if p >= best - 0.05 + 1e-9)

    yb, yd = side(ob.get("yes_dollars"))
    nb, nd = side(ob.get("no_dollars"))
    return {"best_yes_bid": yb, "best_no_bid": nb, "yes_depth_5c": yd, "no_depth_5c": nd}


def snapshot_before_close(candle_list: list[dict], target_ts: int) -> dict | None:
    """Last hourly candle ending at or before target_ts with a two-sided quote."""
    best = None
    for c in candle_list:
        if c["end_period_ts"] > target_ts:
            continue
        bid = _f((c.get("yes_bid") or {}).get("close_dollars"))
        ask = _f((c.get("yes_ask") or {}).get("close_dollars"))
        if bid is None or ask is None or ask <= 0 or bid >= ask:
            continue
        if best is None or c["end_period_ts"] > best["ts"]:
            best = {"ts": c["end_period_ts"], "yes_bid": bid, "yes_ask": ask}
    return best


def one_per_event(rows) -> list:
    """Keep one market per event so complementary sides are not double counted.

    For NHL games this is the home team's market; otherwise the first ticker. Events whose
    side is already snapshotted are not in `rows`, so a re-run only fills gaps."""
    by_event: dict[str, list] = {}
    for r in rows:
        by_event.setdefault(r["event_ticker"], []).append(r)
    out = []
    for ev, rs in by_event.items():
        pick = None
        parsed = parse_nhl_event(ev, KALSHI_NHL_CODES) if ev.startswith("KXNHLGAME") else None
        if parsed:
            home = parsed[2]
            pick = next(
                (
                    r
                    for r in rs
                    if NHL_CODE_FIX.get(
                        r["ticker"].rsplit("-", 1)[-1], r["ticker"].rsplit("-", 1)[-1]
                    )
                    == home
                ),
                None,
            )
        if pick is None and not parsed:
            pick = min(rs, key=lambda r: r["ticker"])
        if pick is not None:
            out.append(pick)
    return out


def _iso_ts(text: str) -> int:
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())


def pull_snapshots(
    conn: sqlite3.Connection,
    series: str,
    hours_before: float,
    cache_dir: str | Path,
    max_markets: int = 2000,
) -> int:
    """For settled markets without a snapshot, fetch hourly candles and store the price
    `hours_before` the close. One request per market, cached forever on disk."""
    rows = conn.execute(
        "SELECT m.ticker, m.event_ticker, m.close_time FROM pm_markets m"
        " LEFT JOIN pm_snapshots s ON s.ticker = m.ticker AND s.hours_before_close = ?"
        " WHERE m.series_ticker = ? AND m.result IN ('yes','no') AND s.ticker IS NULL"
        " ORDER BY m.close_time DESC",
        (hours_before, series),
    ).fetchall()
    rows = one_per_event(rows)[:max_markets]
    n = 0
    for i, r in enumerate(rows, 1):
        close = _iso_ts(r["close_time"])
        target = close - int(hours_before * 3600)
        try:
            cl = candles(series, r["ticker"], target - 2 * 86400, target, cache_dir=cache_dir)
        except HttpError as exc:
            if exc.status != 404:
                raise
            cl = []
        snap = snapshot_before_close(cl, target)
        # A row with NULL prices records "no usable quote" so the market is not retried.
        snap = snap or {"ts": 0, "yes_bid": None, "yes_ask": None}
        conn.execute(
            "INSERT OR REPLACE INTO pm_snapshots VALUES (?,?,?,?,?)",
            (r["ticker"], hours_before, snap["ts"], snap["yes_bid"], snap["yes_ask"]),
        )
        n += snap["yes_bid"] is not None
        if i % 25 == 0:
            conn.commit()  # short write transactions so other commands are not locked out
        if i % 200 == 0:
            print(f"  {series}: {i}/{len(rows)} price histories checked", flush=True)
    conn.commit()
    return n


def parse_nhl_event(event_ticker: str, valid: set[str]) -> tuple[str, str, str] | None:
    """'KXNHLGAME-26NOV29VANBOS' -> ('2026-11-29', 'VAN', 'BOS') using known codes to split."""
    try:
        tail = event_ticker.split("-")[1]
        dt = datetime.strptime(tail[:7], "%y%b%d")
    except (IndexError, ValueError):
        return None
    teams = tail[7:]
    for i in (2, 3):
        a, h = teams[:i], teams[i:]
        if a in valid and h in valid:
            return dt.strftime("%Y-%m-%d"), NHL_CODE_FIX.get(a, a), NHL_CODE_FIX.get(h, h)
    return None


KALSHI_NHL_CODES = {
    "ANA", "BOS", "BUF", "CAR", "CBJ", "CGY", "CHI", "COL", "DAL", "DET", "EDM", "FLA", "LA",
    "MIN", "MTL", "NJ", "NSH", "NYI", "NYR", "OTT", "PHI", "PIT", "SEA", "SJ", "STL", "TB",
    "TOR", "UTA", "VAN", "VGK", "WPG", "WSH",
}  # fmt: skip

"""Sportsbook moneylines (DraftKings, FanDuel and other US books) via The Odds API.

We use an aggregator with a published API instead of scraping the books, whose terms forbid
scraping. The key is read from the ODDS_API_KEY environment variable at run time and never
written anywhere: not to disk, not to the cache (cache keys use a redacted URL), not to logs.

Free tier (check https://the-odds-api.com for current terms): about 500 credits a month.
One call to /odds with one region and one market costs 1 credit and returns every upcoming
game in that sport, so one pull per day per sport is about 30 credits a month.
"""

import os
import sqlite3
from datetime import UTC, datetime

from ..http import get_json

BASE = "https://api.the-odds-api.com/v4"
ENV_KEY = "ODDS_API_KEY"
SPORTS = {"NHL": "icehockey_nhl", "NBA": "basketball_nba", "NFL": "americanfootball_nfl"}


class MissingKey(RuntimeError):
    pass


SIGNUP_HELP = (
    "The Odds API needs a free key for sportsbook lines (DraftKings, FanDuel, ...).\n"
    "  1. Sign up for the free plan at https://the-odds-api.com (email only).\n"
    "  2. Save it as a user environment variable, in PowerShell:\n"
    '       [Environment]::SetEnvironmentVariable("ODDS_API_KEY", "<your key>", "User")\n'
    "     then open a new terminal. Never put the key in this repo or in config.yaml."
)


def api_key() -> str:
    key = os.environ.get(ENV_KEY, "").strip()
    if not key:
        raise MissingKey(SIGNUP_HELP)
    return key


def fetch_odds(league: str, regions: str = "us") -> tuple[list[dict], dict]:
    """Current h2h (moneyline) odds for every upcoming game in the league.

    Returns (events, quota) where quota has requests used/remaining from the response headers.
    """
    body, headers = get_json(
        f"{BASE}/sports/{SPORTS[league]}/odds",
        params={
            "apiKey": api_key(),
            "regions": regions,
            "markets": "h2h",
            "oddsFormat": "american",
            "dateFormat": "iso",
        },
        want_headers=True,
    )
    low = {k.lower(): v for k, v in headers.items()}
    quota = {
        "used": low.get("x-requests-used"),
        "remaining": low.get("x-requests-remaining"),
        "last_cost": low.get("x-requests-last"),
    }
    return body, quota


def flatten(events: list[dict], league: str, pulled_at: str | None = None) -> list[dict]:
    pulled_at = pulled_at or datetime.now(UTC).isoformat(timespec="seconds")
    rows = []
    for ev in events:
        for bk in ev.get("bookmakers", []):
            for mk in bk.get("markets", []):
                if mk.get("key") != "h2h":
                    continue
                for oc in mk.get("outcomes", []):
                    rows.append(
                        {
                            "pulled_at": pulled_at,
                            "sport": league,
                            "event_id": ev["id"],
                            "commence_time": ev["commence_time"],
                            "home_team": ev["home_team"],
                            "away_team": ev["away_team"],
                            "book": bk["key"],
                            "book_update": mk.get("last_update") or bk.get("last_update"),
                            "outcome": oc["name"],
                            "american": int(oc["price"]),
                        }
                    )
    return rows


def save_lines(conn: sqlite3.Connection, rows: list[dict]) -> int:
    if not rows:
        return 0
    cols = list(rows[0])
    conn.executemany(
        f"INSERT OR REPLACE INTO odds_lines ({','.join(cols)})"
        f" VALUES ({','.join('?' * len(cols))})",
        [tuple(r[c] for c in cols) for r in rows],
    )
    conn.commit()
    return len(rows)


def latest_lines(conn: sqlite3.Connection, league: str) -> list[sqlite3.Row]:
    """Rows from the most recent pull for the league."""
    return conn.execute(
        "SELECT * FROM odds_lines WHERE sport = ? AND pulled_at ="
        " (SELECT MAX(pulled_at) FROM odds_lines WHERE sport = ?)",
        (league, league),
    ).fetchall()

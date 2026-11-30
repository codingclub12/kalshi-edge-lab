"""NHL results and schedule from the free public NHL web API (no key)."""

import re
import sqlite3
import unicodedata
from pathlib import Path

from ..http import HttpError, get_json

BASE = "https://api-web.nhle.com/v1"
FINAL = {"FINAL", "OFF"}


def team_names(cache_dir: str | Path | None = None) -> dict[str, str]:
    """{'TOR': 'Toronto Maple Leafs', ...} for the current league."""
    st = get_json(f"{BASE}/standings/now", cache_dir=cache_dir, max_age_s=86400)
    return {t["teamAbbrev"]["default"]: t["teamName"]["default"] for t in st["standings"]}


def norm(name: str) -> str:
    name = unicodedata.normalize("NFKD", name)
    name = "".join(c for c in name if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z ]", "", name.replace(".", "")).strip()


def abbrev_for(name: str, names: dict[str, str]) -> str | None:
    """Map a full team name from another source (e.g. 'Montreal Canadiens') to 'MTL'."""
    target = norm(name)
    for ab, full in names.items():
        if norm(full) == target:
            return ab
    # Fall back to the nickname (last word), which is unique in the NHL.
    last = target.split()[-1:] if target else []
    hits = [ab for ab, full in names.items() if norm(full).split()[-1:] == last]
    return hits[0] if len(hits) == 1 else None


def season_games(team: str, season: int, cache_dir, max_age_s=None) -> list[dict]:
    return get_json(
        f"{BASE}/club-schedule-season/{team}/{season}", cache_dir=cache_dir, max_age_s=max_age_s
    ).get("games", [])


def game_row(g: dict) -> dict:
    return {
        "game_id": g["id"],
        "season": g["season"],
        "game_type": g["gameType"],
        "game_date": g["gameDate"],
        "start_utc": g.get("startTimeUTC"),
        "away": g["awayTeam"]["abbrev"],
        "home": g["homeTeam"]["abbrev"],
        "away_score": g["awayTeam"].get("score"),
        "home_score": g["homeTeam"].get("score"),
        "last_period": (g.get("gameOutcome") or {}).get("lastPeriodType"),
        "state": g["gameState"],
    }


def save_games(conn: sqlite3.Connection, rows: list[dict]) -> int:
    if not rows:
        return 0
    cols = list(rows[0])
    conn.executemany(
        f"INSERT OR REPLACE INTO nhl_games ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
        [tuple(r[c] for c in cols) for r in rows],
    )
    conn.commit()
    return len(rows)


def pull_seasons(
    conn: sqlite3.Connection, seasons: list[int], teams: list[str], cache_dir, current: int
) -> int:
    """Store regular-season and playoff games. Past seasons are cached forever; the current
    season is refetched when the cache is older than 3 hours."""
    seen = {}
    for season in seasons:
        age = 3 * 3600 if season == current else None
        for team in teams:
            try:
                games = season_games(team, season, cache_dir, age)
            except HttpError:  # team did not exist that season
                continue
            for g in games:
                if g["gameType"] in (2, 3):
                    seen[g["id"]] = game_row(g)
    return save_games(conn, list(seen.values()))

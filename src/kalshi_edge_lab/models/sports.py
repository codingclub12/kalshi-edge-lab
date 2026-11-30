"""NHL: the model against Kalshi prices (backtest) and today's price gaps (live).

Backtest: for every settled Kalshi NHL game market with a pre-game price snapshot, compare
the walk-forward Elo / Poisson probability with the market's mid price, then simulate
buying whichever side the model likes at the executable ask plus taker fee.

Live: for each open Kalshi NHL game, line up the Kalshi ask, the de-vigged consensus of the
sportsbooks (DraftKings, FanDuel, ...) and the model, and flag where the Kalshi ask plus fee
is cheaper than the consensus fair probability by more than a threshold.
"""

import math
import sqlite3
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from ..fees import taker_fee
from ..sources.exchange_public import KALSHI_NHL_CODES, NHL_CODE_FIX, parse_nhl_event
from . import nhl_elo
from .odds_math import consensus

EASTERN = ZoneInfo("America/New_York")


def finished_games(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM nhl_games WHERE state IN ('FINAL','OFF') AND home_score IS NOT NULL"
        " ORDER BY game_date, game_id"
    ).fetchall()
    return [dict(r) for r in rows]


def _market_side(ticker: str) -> str:
    code = ticker.rsplit("-", 1)[-1]
    return NHL_CODE_FIX.get(code, code)


def market_backtest(
    conn: sqlite3.Connection,
    hours_before: float = 6,
    params_by_season: dict[int, dict] | None = None,
    thresholds: tuple[float, ...] = (0.0, 0.02, 0.04, 0.06, 0.08),
) -> dict:
    """`params_by_season` maps season -> {"k", "home_adv"} chosen on earlier seasons only
    (from nhl_elo.walk_forward). Seasons without an entry use the defaults."""
    games = finished_games(conn)
    if not games:
        return {"n": 0}
    params_by_season = params_by_season or {}
    elo_p = {}
    for season in sorted({g["season"] for g in games}):
        prm = params_by_season.get(season, {})
        ep = nhl_elo.EloParams(k=prm.get("k", 8), home_adv=prm.get("home_adv", 20))
        upto = [g for g in games if g["season"] <= season]
        for g, p in nhl_elo.run(nhl_elo.Elo(ep), upto):
            if g["season"] == season:
                elo_p[g["game_id"]] = p
    poi_p = {g["game_id"]: p for g, p in nhl_elo.run(nhl_elo.PoissonGoals(), games)}
    by_key = {(g["game_date"], g["away"], g["home"]): g for g in games}

    snaps = conn.execute(
        "SELECT m.ticker, m.event_ticker, m.result, s.yes_bid, s.yes_ask FROM pm_snapshots s"
        " JOIN pm_markets m ON m.ticker = s.ticker"
        " WHERE m.series_ticker = 'KXNHLGAME' AND s.hours_before_close = ?"
        " AND m.result IN ('yes','no') AND s.yes_bid IS NOT NULL",
        (hours_before,),
    ).fetchall()
    rows = []
    for s in snaps:
        parsed = parse_nhl_event(s["event_ticker"], KALSHI_NHL_CODES)
        if not parsed or _market_side(s["ticker"]) != parsed[2]:
            continue
        g = by_key.get(parsed)
        if g is None:
            continue
        y = int(g["home_score"] > g["away_score"])
        if y != int(s["result"] == "yes"):
            continue  # disagreement between sources; skip rather than guess
        pe, pp = elo_p[g["game_id"]], poi_p[g["game_id"]]
        rows.append(
            {
                "date": g["game_date"],
                "season": g["season"],
                "y": y,
                "bid": s["yes_bid"],
                "ask": s["yes_ask"],
                "mid": (s["yes_bid"] + s["yes_ask"]) / 2,
                "elo": pe,
                "poisson": pp,
                "blend": (pe + pp) / 2,
            }
        )
    rows.sort(key=lambda r: r["date"])
    # Skip each season's first 3 weeks: ratings are mostly carried over then.
    rows = [r for r in rows if not (r["date"][5:7] == "10" and int(r["date"][8:]) < 21)]
    out = {
        "n": len(rows),
        "from": rows[0]["date"] if rows else None,
        "to": rows[-1]["date"] if rows else None,
    }
    for name in ("mid", "elo", "poisson", "blend"):
        out[f"score_{name}"] = nhl_elo.score([(r[name], r["y"]) for r in rows])
    bets = {}
    for model in ("elo", "poisson", "blend"):
        for thr in thresholds:
            bets[(model, thr)] = simulate(rows, model, thr)
    out["bets"] = bets
    out["rows"] = rows
    return out


def simulate(rows: list[dict], model: str, thr: float) -> dict:
    """One contract per game on the side the model prefers when model prob minus
    (ask + fee) exceeds thr. Buying the away side means buying NO on the home market at
    1 - yes_bid."""
    n = wins = 0
    cost = payout = 0.0
    for r in rows:
        p = r[model]
        yes_px, no_px = r["ask"], 1 - r["bid"]
        cand = []
        if 0 < yes_px < 1:
            cand.append((p - yes_px - taker_fee(yes_px), yes_px, r["y"] == 1))
        if 0 < no_px < 1:
            cand.append(((1 - p) - no_px - taker_fee(no_px), no_px, r["y"] == 0))
        if not cand:
            continue
        edge, px, won = max(cand)
        if edge <= thr:
            continue
        n += 1
        wins += won
        cost += px + taker_fee(px)
        payout += 1.0 if won else 0.0
    roi = (payout - cost) / cost if cost else 0.0
    # Rough standard error of ROI per bet, for honesty about noise.
    se = math.sqrt(n * 0.25) / cost if cost else 0.0
    return {"bets": n, "wins": wins, "cost": cost, "pnl": payout - cost, "roi": roi, "roi_se": se}


def format_backtest(res: dict) -> str:
    if not res.get("n"):
        return "NHL model vs Kalshi: no matched games yet (pull nhl and kalshi first)."
    lines = [
        f"NHL model vs Kalshi pre-game price ({res['n']} games, {res['from']} to {res['to']})",
        "  predictor   log loss  Brier   accuracy",
    ]
    for name in ("mid", "elo", "poisson", "blend"):
        s = res[f"score_{name}"]
        label = "kalshi mid" if name == "mid" else name
        lines.append(f"  {label:<10}  {s['log_loss']:.4f}   {s['brier']:.4f}  {s['accuracy']:.3f}")
    lines.append("  Lower log loss / Brier is better. If the market beats the model, the model")
    lines.append("  has nothing to add on its own and any 'edge' it finds is mostly its error.")
    lines.append("")
    lines.append("  Simulated bets at the ask + taker fee (1 contract each):")
    lines.append("  model    edge>  bets  wins     pnl     ROI   (+/- 1 se)")
    for (model, thr), b in res["bets"].items():
        lines.append(
            f"  {model:<8} {thr:.2f}  {b['bets']:>5} {b['wins']:>5}  {b['pnl']:+7.2f}"
            f"  {b['roi']:+6.1%}  (+/- {b['roi_se']:.1%})"
        )
    return "\n".join(lines)


def _eastern_date(iso: str) -> str:
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return dt.astimezone(EASTERN).strftime("%Y-%m-%d")


def live_gaps(
    conn: sqlite3.Connection,
    team_names: dict[str, str] | None,
    threshold: float = 0.03,
    min_books: int = 2,
) -> list[dict]:
    """One row per side of each open Kalshi NHL game. `flagged` is set when the Kalshi ask
    plus fee is below the book consensus by more than `threshold`; without book lines the
    model is used and the threshold is doubled, because the model is weaker than the books."""
    from ..sources.nhl_schedule import abbrev_for
    from ..sources.odds_api import latest_lines

    games = finished_games(conn)
    elo, poi = nhl_elo.current_models(games)

    books: dict[tuple, dict] = {}
    if team_names:
        lines = latest_lines(conn, "NHL")
        by_event: dict[str, list] = {}
        for ln in lines:
            by_event.setdefault(ln["event_id"], []).append(dict(ln))
        for evl in by_event.values():
            e = evl[0]
            home, away = (
                abbrev_for(e["home_team"], team_names),
                abbrev_for(e["away_team"], team_names),
            )
            if not home or not away:
                continue
            cons = consensus(evl)
            key = (_eastern_date(e["commence_time"]), away, home)
            books[key] = {abbrev_for(name, team_names): v for name, v in cons.items()}

    markets = conn.execute(
        "SELECT * FROM pm_markets WHERE series_ticker = 'KXNHLGAME' AND status = 'active'"
    ).fetchall()
    run_at = datetime.now(UTC).isoformat(timespec="seconds")
    out = []
    for m in markets:
        parsed = parse_nhl_event(m["event_ticker"], KALSHI_NHL_CODES)
        if not parsed or m["yes_ask"] is None or not 0 < m["yes_ask"] < 1:
            continue
        date, away, home = parsed
        team = _market_side(m["ticker"])
        p_home = (elo.prob_home(home, away) + poi.prob_home(home, away)) / 2
        model_p = p_home if team == home else 1 - p_home
        fee = taker_fee(m["yes_ask"])
        cost = m["yes_ask"] + fee
        b = books.get(parsed, {}).get(team)
        book_fair = b["fair"] if b else None
        n_books = b["n_books"] if b else 0
        edge_b = book_fair - cost if book_fair is not None else None
        edge_m = model_p - cost
        if book_fair is not None and n_books >= min_books:
            flagged = edge_b > threshold
        else:
            flagged = edge_m > 2 * threshold
        out.append(
            {
                "run_at": run_at,
                "league": "NHL",
                "game_date": date,
                "game": f"{away}@{home}",
                "team": team,
                "pm_ticker": m["ticker"],
                "pm_ask": m["yes_ask"],
                "pm_fee": fee,
                "book_fair": book_fair,
                "n_books": n_books,
                "model_prob": model_p,
                "edge_vs_books": edge_b,
                "edge_vs_model": edge_m,
                "flagged": int(flagged),
            }
        )
    out.sort(key=lambda r: (r["game_date"], r["game"], r["team"]))
    return out


def save_gaps(conn: sqlite3.Connection, rows: list[dict]) -> None:
    if not rows:
        return
    cols = list(rows[0])
    conn.executemany(
        f"INSERT INTO gaps ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
        [tuple(r[c] for c in cols) for r in rows],
    )
    conn.commit()


def format_gaps(rows: list[dict], only_flagged: bool = False) -> str:
    shown = [r for r in rows if r["flagged"] or not only_flagged]
    if not shown:
        return "No open Kalshi NHL games matched." if not rows else "No gaps flagged."
    lines = ["date        game        team  kalshi ask+fee  books fair (n)  model   edge   flag"]
    for r in shown:
        bf = (
            f"{r['book_fair']:.3f} ({r['n_books']})" if r["book_fair"] is not None else "   -   (0)"
        )
        edge = r["edge_vs_books"] if r["edge_vs_books"] is not None else r["edge_vs_model"]
        src = "b" if r["edge_vs_books"] is not None else "m"
        lines.append(
            f"{r['game_date']}  {r['game']:<10}  {r['team']:<4}  "
            f"{r['pm_ask']:.2f}+{r['pm_fee']:.3f}"
            f"     {bf:<14}  {r['model_prob']:.3f}  {edge:+.3f}{src}  {'*' if r['flagged'] else ''}"
        )
    lines.append("edge = fair probability - (ask + fee); b = vs book consensus, m = vs model only.")
    return "\n".join(lines)

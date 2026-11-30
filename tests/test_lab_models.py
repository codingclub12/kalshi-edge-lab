import random

import numpy as np
import pandas as pd
import pytest

from conftest import load_fixture
from kalshi_edge_lab import paper, store, summary
from kalshi_edge_lab.models import calibration, nhl_elo, odds_math, sports, stocks_bt
from kalshi_edge_lab.sources import exchange_public as ex
from kalshi_edge_lab.sources import odds_api

# ----------------------------------------------------------------- odds math


def test_american_conversions():
    assert odds_math.american_to_prob(150) == pytest.approx(0.4)
    assert odds_math.american_to_prob(-150) == pytest.approx(0.6)
    assert odds_math.american_to_prob(100) == pytest.approx(0.5)
    assert odds_math.prob_to_american(0.6) == -150
    assert odds_math.prob_to_american(0.4) == 150
    with pytest.raises(ValueError):
        odds_math.american_to_prob(50)


def test_devig_methods():
    implied = [odds_math.american_to_prob(-150), odds_math.american_to_prob(125)]
    assert odds_math.overround(implied) == pytest.approx(0.0444, abs=1e-3)
    mult = odds_math.devig_multiplicative(implied)
    power = odds_math.devig_power(implied)
    assert sum(mult) == pytest.approx(1) and sum(power) == pytest.approx(1, abs=1e-8)
    # Power takes relatively more margin off the underdog.
    assert power[1] < mult[1] and power[0] > mult[0]


def test_consensus_skips_partial_books():
    events = load_fixture("odds_nhl_h2h.json")
    rows = odds_api.flatten(events, "NHL")
    cons = odds_math.consensus(rows)
    assert set(cons) == {"Boston Bruins", "Montréal Canadiens"}
    assert cons["Boston Bruins"]["n_books"] == 2
    assert sum(v["fair"] for v in cons.values()) == pytest.approx(1)
    assert 0.57 < cons["Boston Bruins"]["fair"] < 0.59
    assert cons["Boston Bruins"]["best_american"] == -146


# ----------------------------------------------------------------- NHL models


def _season_games(seed=1, seasons=(2021, 2022, 2023), per_season=400):
    """Synthetic league: team strength fixed, home edge, scores from Poisson."""
    rng = random.Random(seed)
    nrng = np.random.default_rng(seed)
    teams = [f"T{i:02d}" for i in range(16)]
    strength = {t: rng.gauss(0, 0.25) for t in teams}
    games, gid = [], 0
    for s in seasons:
        for i in range(per_season):
            h, a = rng.sample(teams, 2)
            lh = np.exp(1.1 + strength[h] - strength[a] + 0.05)
            la = np.exp(1.0 + strength[a] - strength[h])
            hs, as_ = int(nrng.poisson(lh)), int(nrng.poisson(la))
            last = "REG"
            if hs == as_:
                last = "OT"
                if rng.random() < 0.52:
                    hs += 1
                else:
                    as_ += 1
            gid += 1
            day = f"{s}-{1 + i // 40:02d}-{1 + i % 28:02d}"
            games.append(
                {
                    "game_id": gid,
                    "season": s,
                    "game_date": day,
                    "home": h,
                    "away": a,
                    "home_score": hs,
                    "away_score": as_,
                    "last_period": last,
                }
            )
    return games


def test_elo_basics():
    elo = nhl_elo.Elo()
    assert elo.prob_home("A", "B") > 0.5  # home advantage
    p = elo.update({"season": 1, "home": "A", "away": "B", "home_score": 5, "away_score": 1})
    assert 0.5 < p < 0.6
    assert elo.ratings["A"] > 1500 > elo.ratings["B"]
    assert elo.ratings["A"] + elo.ratings["B"] == pytest.approx(3000)


def test_poisson_probability_is_valid():
    m = nhl_elo.PoissonGoals()
    p = m.prob_home("A", "B")
    assert 0.45 < p < 0.65


def test_walk_forward_beats_home_rate_on_skilled_league():
    res = nhl_elo.walk_forward(_season_games(), [2023])
    r = res[2023]
    assert r["elo"]["n"] == 400
    assert r["elo"]["log_loss"] < r["home_rate"]["log_loss"]
    assert r["poisson"]["log_loss"] < r["home_rate"]["log_loss"]


# ----------------------------------------------------------------- Kalshi calibration


def test_calibration_table_and_roi():
    rows = [
        {"yes_bid": 0.18, "yes_ask": 0.22, "result": "yes" if i < 2 else "no"} for i in range(10)
    ]
    rows += [{"yes_bid": 0.78, "yes_ask": 0.82, "result": "yes"} for _ in range(10)]
    table = calibration.calibration_table(rows)
    assert [b["n"] for b in table] == [10, 10]
    low, high = table
    assert low["hit_rate"] == 0.2 and high["hit_rate"] == 1.0
    # Buying YES at 0.22 + fee on a 20% hitter loses money; on a 100% hitter at 0.82, wins.
    assert low["roi_buy_yes"] < 0 < high["roi_buy_yes"]
    s = calibration.summary(rows)
    assert s["n"] == 20 and 0 < s["brier"] < 0.25
    assert "hypothesis" in calibration.format_report(rows, "t")


# ----------------------------------------------------------------- sports backtest and gaps


def _seed_market(conn, ticker, event, status, result, bid, ask):
    conn.execute(
        "INSERT INTO pm_markets (ticker, event_ticker, series_ticker, status, result, yes_bid,"
        " yes_ask, close_time, fetched_at)"
        " VALUES (?,?,'KXNHLGAME',?,?,?,?,'2026-11-02T03:00:00Z','t')",
        (ticker, event, status, result, bid, ask),
    )


def test_market_backtest_and_simulate():
    conn = store.connect(":memory:")
    games = _season_games(seasons=(2025,), per_season=200)
    for g in games:
        conn.execute(
            "INSERT INTO nhl_games (game_id, season, game_type, game_date, away, home, away_score,"
            " home_score, last_period, state) VALUES (?,?,2,?,?,?,?,?,?, 'OFF')",
            (
                g["game_id"],
                g["season"],
                g["game_date"],
                g["away"],
                g["home"],
                g["away_score"],
                g["home_score"],
                g["last_period"],
            ),
        )
    # Map synthetic team codes to Kalshi-parseable ones.
    real = sorted(ex.KALSHI_NHL_CODES - {"LA", "NJ", "SJ", "TB"})[:16]
    code = {f"T{i:02d}": real[i] for i in range(16)}
    conn.execute("UPDATE nhl_games SET away = away, home = home")
    for t, c in code.items():
        conn.execute("UPDATE nhl_games SET away = ? WHERE away = ?", (c, t))
        conn.execute("UPDATE nhl_games SET home = ? WHERE home = ?", (c, t))
    rows = conn.execute("SELECT * FROM nhl_games").fetchall()
    for g in rows[100:]:
        d = pd.Timestamp(g["game_date"]).strftime("%y%b%d").upper()
        ev = f"KXNHLGAME-{d}{g['away']}{g['home']}"
        res = "yes" if g["home_score"] > g["away_score"] else "no"
        _seed_market(conn, f"{ev}-{g['home']}", ev, "finalized", res, 0.50, 0.52)
        conn.execute(
            "INSERT INTO pm_snapshots VALUES (?, 6, 0, 0.50, 0.52)", (f"{ev}-{g['home']}",)
        )
    conn.commit()
    out = sports.market_backtest(conn)
    assert out["n"] > 50
    assert "kalshi mid" in sports.format_backtest(out)
    b = out["bets"][("elo", 0.0)]
    assert b["bets"] <= out["n"]


def test_simulate_uses_ask_and_fee():
    rows = [
        {"elo": 0.9, "ask": 0.5, "bid": 0.48, "y": 1},
        {"elo": 0.9, "ask": 0.5, "bid": 0.48, "y": 0},
    ]
    r = sports.simulate(rows, "elo", 0.0)
    assert r["bets"] == 2 and r["wins"] == 1
    fee = 0.07 * 0.5 * 0.5
    assert r["pnl"] == pytest.approx(1 - 2 * (0.5 + fee))


def test_live_gaps_flags_cheap_side():
    conn = store.connect(":memory:")
    conn.execute(
        "INSERT INTO nhl_games VALUES (1, 20262027, 2, '2026-11-01', NULL, 'MTL', 'BOS', 2, 3,"
        " 'REG', 'OFF')"
    )
    ev = "KXNHLGAME-26DEC01MTLBOS"
    _seed_market(conn, f"{ev}-BOS", ev, "active", None, 0.48, 0.50)  # books say ~0.58
    _seed_market(conn, f"{ev}-MTL", ev, "active", None, 0.48, 0.52)
    odds_api.save_lines(conn, odds_api.flatten(load_fixture("odds_nhl_h2h.json"), "NHL"))
    conn.commit()
    names = {"MTL": "Montréal Canadiens", "BOS": "Boston Bruins"}
    rows = sports.live_gaps(conn, names, threshold=0.03)
    by_team = {r["team"]: r for r in rows}
    assert by_team["BOS"]["flagged"] == 1 and by_team["BOS"]["n_books"] == 2
    assert by_team["MTL"]["flagged"] == 0
    assert by_team["BOS"]["edge_vs_books"] == pytest.approx(
        by_team["BOS"]["book_fair"] - 0.50 - 0.07 * 0.25
    )
    sports.save_gaps(conn, rows)
    assert paper.record_gap_trades(conn, rows) == 1
    assert paper.record_gap_trades(conn, rows) == 0  # once per market
    conn.execute("UPDATE pm_markets SET result = 'yes' WHERE ticker = ?", (f"{ev}-BOS",))
    assert paper.settle_market_trades(conn) == 1
    pnl = conn.execute("SELECT pnl FROM paper_trades").fetchone()[0]
    assert pnl == pytest.approx(1 - 0.50 - 0.07 * 0.25)


# ----------------------------------------------------------------- stocks


def _prices(n=1500, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2004-01-01", periods=n)
    cols = ["SPY", *stocks_bt.SECTORS]
    rets = rng.normal(0.0003, 0.01, size=(n, len(cols)))
    return pd.DataFrame(100 * np.cumprod(1 + rets, axis=0), index=idx, columns=cols)


def test_simulate_buy_hold_matches_asset_without_costs():
    px = _prices()
    tgt = stocks_bt.target_weights(px, "buy_hold", {})
    r = stocks_bt.simulate(px, tgt, cost_bps=0, lag=0)
    growth = (1 + r.returns).prod()
    assert growth == pytest.approx(px["SPY"].iloc[-1] / px["SPY"].iloc[0], rel=1e-9)


def test_costs_reduce_returns_and_lag_blocks_lookahead():
    px = _prices()
    # A cheating target: hold tomorrow's best sector, known in advance.
    fwd = px[stocks_bt.SECTORS].pct_change().shift(-1)
    tgt = pd.DataFrame(0.0, index=px.index[:-1], columns=px.columns)
    for d in tgt.index:
        tgt.loc[d, fwd.loc[d].idxmax()] = 1.0
    cheat = stocks_bt.simulate(px, tgt, cost_bps=0, lag=0)
    lagged = stocks_bt.simulate(px, tgt, cost_bps=0, lag=1)
    costly = stocks_bt.simulate(px, tgt, cost_bps=10, lag=1)
    assert cheat.returns.mean() > 0.003  # the look-ahead is visible with no lag
    assert abs(lagged.returns.mean()) < 0.002  # gone once trades fill a day later
    assert costly.returns.sum() < lagged.returns.sum()


def test_walk_forward_runs_and_formats():
    px = _prices(n=252 * 9)
    res = stocks_bt.run_all(px, start_year=2009)
    assert set(res) == set(stocks_bt.GRIDS)
    text = stocks_bt.format_results(res, 5)
    assert "buy_hold" in text and "Excess over buy-and-hold" in text
    tg = stocks_bt.current_targets(px, res)
    assert tg["buy_hold"] == {"SPY": 1.0}
    assert sum(tg["momentum"].values()) == pytest.approx(1.0)


def test_stock_paper_log_rolls():
    conn = store.connect(":memory:")
    paper.record_stock_targets(conn, {"trend": {"SPY": 1.0}}, {"SPY": 100.0})
    assert paper.record_stock_targets(conn, {"trend": {"SPY": 1.0}}, {"SPY": 101.0}) == 0
    paper.record_stock_targets(conn, {"trend": {"XLK": 1.0}}, {"SPY": 110.0, "XLK": 50.0})
    row = conn.execute("SELECT pnl FROM paper_trades WHERE instrument = 'SPY'").fetchone()
    assert row["pnl"] == pytest.approx(0.10 - 2 * 0.0005)


# ----------------------------------------------------------------- local AI hook


def test_summary_is_local_only(monkeypatch):
    with pytest.raises(ValueError):
        summary._local_only("http://example.com:11434")
    summary._local_only("http://localhost:11434")
    assert "Paper log" in summary.build_prompt("gaps", "Paper log: empty.", "none")

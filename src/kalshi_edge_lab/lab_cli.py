"""markets-lab: free-data research lab for prediction markets, sportsbook lines and stocks.

Research only. Reads public data, runs models and backtests, keeps a paper-trade log.
It has no order, account or deposit code for any exchange, sportsbook or broker.
"""

import argparse
import sys
from datetime import UTC, date, datetime
from pathlib import Path

from . import paper, store
from .models import calibration, nhl_elo, sports
from .sources import exchange_public as ex
from .sources import nhl_schedule, odds_api

CAL_SERIES = ["KXNHLGAME", "KXNBAGAME", "KXNFLGAME"]
NHL_SEASONS = [20212022, 20222023, 20232024, 20242025, 20252026, 20262027]
CURRENT_NHL_SEASON = 20262027


def _paths(args) -> tuple[Path, Path, Path]:
    root = Path(args.data_dir)
    return root / "markets_lab.sqlite", root / "cache", root / "reports"


def _write_report(reports: Path, name: str, text: str) -> Path:
    reports.mkdir(parents=True, exist_ok=True)
    p = reports / f"{date.today().isoformat()}-{name}.txt"
    p.write_text(text + "\n", encoding="utf-8")
    return p


# ---------------------------------------------------------------- pulls


def pull_kalshi(conn, cache: Path, series: list[str], historical: bool, max_snapshots: int):
    for s in series:
        n_open = ex.save_markets(conn, [ex.market_row(m, s) for m in ex.list_markets(s, "open")])
        n_set = ex.save_markets(conn, [ex.market_row(m, s) for m in ex.list_markets(s, "settled")])
        n_hist = 0
        if historical:
            n_hist = ex.save_markets(
                conn, [ex.market_row(m, s) for m in ex.list_markets(s, historical=True)]
            )
        n_snap = ex.pull_snapshots(conn, s, 6, cache / "kalshi_candles", max_snapshots)
        print(
            f"kalshi {s}: open {n_open}, settled {n_set}, historical {n_hist},"
            f" new snapshots {n_snap}"
        )


def pull_orderbooks(conn, series: str = "KXNHLGAME", limit: int = 40) -> int:
    rows = conn.execute(
        "SELECT ticker FROM pm_markets WHERE series_ticker = ? AND status = 'active'"
        " ORDER BY close_time LIMIT ?",
        (series, limit),
    ).fetchall()
    now = datetime.now(UTC).isoformat(timespec="seconds")
    for r in rows:
        s = ex.book_summary(ex.orderbook(r["ticker"]))
        conn.execute(
            "INSERT OR REPLACE INTO pm_orderbooks VALUES (?,?,?,?,?,?)",
            (
                r["ticker"],
                now,
                s["best_yes_bid"],
                s["best_no_bid"],
                s["yes_depth_5c"],
                s["no_depth_5c"],
            ),
        )
    conn.commit()
    print(f"kalshi order books: {len(rows)} snapshots")
    return len(rows)


def pull_nhl(conn, cache: Path, seasons: list[int]) -> None:
    teams = sorted(nhl_schedule.team_names(cache / "nhl"))
    # Arizona left after 2023-24; its games are picked up from opponents' schedules.
    n = nhl_schedule.pull_seasons(conn, seasons, teams, cache / "nhl", CURRENT_NHL_SEASON)
    print(f"nhl: {n} games stored for seasons {seasons[0]}..{seasons[-1]}")


def pull_odds(conn, leagues: list[str]) -> bool:
    try:
        odds_api.api_key()
    except odds_api.MissingKey as exc:
        print(f"odds: skipped.\n{exc}")
        return False
    for lg in leagues:
        events, quota = odds_api.fetch_odds(lg)
        n = odds_api.save_lines(conn, odds_api.flatten(events, lg))
        print(
            f"odds {lg}: {len(events)} events, {n} lines; credits used {quota['used']},"
            f" remaining {quota['remaining']}"
        )
    return True


def pull_stocks(conn, start: str) -> None:
    from .sources import stocks

    close = stocks.download(stocks.DEFAULT_UNIVERSE, start)
    n = stocks.save_prices(conn, close)
    print(
        f"stocks: {n} daily closes for {len(close.columns)} symbols"
        f" through {close.index[-1]:%Y-%m-%d}"
    )


# ---------------------------------------------------------------- models


def backtest_kalshi(conn, reports: Path) -> str:
    parts = []
    for s in CAL_SERIES:
        rows = calibration.load_snapshots(conn, 6, [s])
        parts.append(
            calibration.format_report(rows, f"Kalshi calibration, {s}, price 6h before close")
        )
    rows = calibration.load_snapshots(conn, 6, CAL_SERIES)
    parts.append(calibration.format_report(rows, "Kalshi calibration, all game series pooled"))
    text = "\n\n".join(parts)
    _write_report(reports, "kalshi-calibration", text)
    return text


def backtest_nhl(conn, reports: Path) -> str:
    games = sports.finished_games(conn)
    wf = nhl_elo.walk_forward(
        games, [s for s in NHL_SEASONS[2:] if any(g["season"] == s for g in games)]
    )
    lines = [
        "NHL walk-forward (each season scored with params fit on earlier seasons only)",
        "  season    model      n    log loss  Brier   accuracy   elo(k, home adv)",
    ]
    for season, r in wf.items():
        for name in ("home_rate", "elo", "poisson", "blend"):
            s = r[name]
            extra = (
                f"  ({r['elo_params']['k']}, {r['elo_params']['home_adv']})"
                if name == "elo"
                else ""
            )
            lines.append(
                f"  {season}  {name:<9} {s['n']:>5}   {s['log_loss']:.4f}   {s['brier']:.4f}"
                f"  {s['accuracy']:.3f}{extra}"
            )
    text = (
        "\n".join(lines)
        + "\n\n"
        + sports.format_backtest(
            sports.market_backtest(
                conn, params_by_season={s: r["elo_params"] for s, r in wf.items()}
            )
        )
    )
    _write_report(reports, "nhl-backtest", text)
    return text


def backtest_stocks(conn, reports: Path, cost_bps: float) -> tuple[str, dict, object]:
    from .models import stocks_bt
    from .sources import stocks

    px = stocks.load_prices(conn)
    res = stocks_bt.run_all(px, cost_bps=cost_bps)
    text = stocks_bt.format_results(res, cost_bps)
    _write_report(reports, "stocks-backtest", text)
    return text, res, px


def run_gaps(conn, cache: Path, threshold: float, show_all: bool) -> tuple[list[dict], str]:
    names = None
    try:
        names = nhl_schedule.team_names(cache / "nhl")
    except Exception as exc:  # noqa: BLE001
        print(f"warning: could not load NHL team names ({exc}); book lines not matched")
    rows = sports.live_gaps(conn, names, threshold)
    sports.save_gaps(conn, rows)
    text = sports.format_gaps(rows, only_flagged=not show_all)
    return rows, text


# ---------------------------------------------------------------- commands


def cmd_pull(conn, args, cache: Path) -> int:
    what = args.what
    if what in ("kalshi", "all"):
        pull_kalshi(conn, cache, args.series or CAL_SERIES, args.historical, args.max_snapshots)
        pull_orderbooks(conn)
    if what in ("nhl", "all"):
        pull_nhl(conn, cache, NHL_SEASONS)
    if what in ("odds", "all"):
        pull_odds(conn, ["NHL"])
    if what in ("stocks", "all"):
        pull_stocks(conn, args.stocks_start)
    return 0


def cmd_backtest(conn, args, reports: Path) -> int:
    if args.which in ("kalshi", "all"):
        print(backtest_kalshi(conn, reports), end="\n\n")
    if args.which in ("nhl", "all"):
        print(backtest_nhl(conn, reports), end="\n\n")
    if args.which in ("stocks", "all"):
        print(backtest_stocks(conn, reports, args.cost_bps)[0])
    return 0


def cmd_gaps(conn, args, cache: Path) -> int:
    rows, text = run_gaps(conn, cache, args.threshold, args.all)
    print(text)
    n = paper.record_gap_trades(conn, rows)
    print(f"paper trades recorded: {n}")
    return 0


def cmd_paper(conn, args) -> int:
    print(f"settled {paper.settle_market_trades(conn)} market paper trades")
    print(paper.format_summary(conn))
    return 0


def cmd_summarize(conn, args, cache: Path, reports: Path, gaps_text: str | None = None) -> int:
    from . import summary

    if gaps_text is None:
        last = conn.execute("SELECT MAX(run_at) FROM gaps").fetchone()[0]
        rows = [dict(r) for r in conn.execute("SELECT * FROM gaps WHERE run_at = ?", (last,))]
        gaps_text = sports.format_gaps(rows, only_flagged=True) if rows else "No gap run yet."
    headline_file = sorted(reports.glob("*-nhl-backtest.txt"))
    headline = headline_file[-1].read_text(encoding="utf-8")[-1500:] if headline_file else "none"
    try:
        model = summary.pick_model(args.model)
        text = summary.generate(
            summary.build_prompt(gaps_text, paper.format_summary(conn), headline), model
        )
    except (OSError, RuntimeError) as exc:
        print(f"summary skipped: local Ollama not reachable or no model ({exc})")
        return 0
    out = _write_report(
        reports,
        "daily-summary",
        f"# Daily note (local model {model}; check numbers against the table below)\n\n"
        f"{text}\n\n## Source data (authoritative)\n\n{gaps_text}\n\n"
        f"{paper.format_summary(conn)}",
    )
    print(text)
    print(f"\n(written by local model {model}; saved to {out})")
    return 0


def cmd_daily(conn, args, cache: Path, reports: Path) -> int:
    """The scheduled job: refresh data, find gaps, update the paper log, optional AI note."""
    pull_kalshi(conn, cache, ["KXNHLGAME"], False, 200)
    pull_orderbooks(conn)
    pull_nhl(conn, cache, [CURRENT_NHL_SEASON])
    pull_odds(conn, ["NHL"])
    _, gaps_text = run_gaps(conn, cache, args.threshold, False)
    rows = [
        dict(r)
        for r in conn.execute("SELECT * FROM gaps WHERE run_at = (SELECT MAX(run_at) FROM gaps)")
    ]
    print(gaps_text)
    print(f"paper trades recorded: {paper.record_gap_trades(conn, rows)}")
    print(f"paper trades settled: {paper.settle_market_trades(conn)}")
    if not args.skip_stocks:
        pull_stocks(conn, "2004-01-01")
        from .sources import stocks

        _, res, px = backtest_stocks(conn, reports, 5.0)
        from .models import stocks_bt

        targets = stocks_bt.current_targets(px, res)
        last = stocks.load_prices(conn).ffill().iloc[-1].to_dict()
        print(f"stock paper entries: {paper.record_stock_targets(conn, targets, last)}")
    print(paper.format_summary(conn))
    _write_report(reports, "gaps", gaps_text)
    if args.ai:
        cmd_summarize(conn, args, cache, reports, gaps_text)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="markets-lab", description=__doc__.splitlines()[0])
    p.add_argument("--data-dir", default="data", help="where the database, cache and reports go")
    sub = p.add_subparsers(dest="command", required=True)

    pu = sub.add_parser("pull", help="download free data")
    pu.add_argument("what", choices=["kalshi", "nhl", "odds", "stocks", "all"])
    pu.add_argument("--series", action="append", help="Kalshi series ticker (repeatable)")
    pu.add_argument("--historical", action="store_true", help="also read Kalshi's archive")
    pu.add_argument("--max-snapshots", type=int, default=5000)
    pu.add_argument("--stocks-start", default="2004-01-01")

    bt = sub.add_parser("backtest", help="run model backtests and save reports")
    bt.add_argument("which", choices=["kalshi", "nhl", "stocks", "all"])
    bt.add_argument("--cost-bps", type=float, default=5.0, help="stock trading cost per side")

    ga = sub.add_parser("gaps", help="compare Kalshi NHL prices with books and the model")
    ga.add_argument("--threshold", type=float, default=0.03)
    ga.add_argument("--all", action="store_true", help="show every market, not only flagged")

    sub.add_parser("paper", help="settle and summarise the paper log")

    sm = sub.add_parser("summarize", help="local Ollama writes a note on the latest gaps")
    sm.add_argument("--model", help="Ollama model name (default: qwen3:8b if installed)")

    da = sub.add_parser("daily", help="the daily job: pull, gaps, paper log, optional AI note")
    da.add_argument("--threshold", type=float, default=0.03)
    da.add_argument("--ai", action="store_true", help="write a local-AI summary at the end")
    da.add_argument("--model")
    da.add_argument("--skip-stocks", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    db, cache, reports = _paths(args)
    conn = store.connect(db)
    try:
        if args.command == "pull":
            return cmd_pull(conn, args, cache)
        if args.command == "backtest":
            return cmd_backtest(conn, args, reports)
        if args.command == "gaps":
            return cmd_gaps(conn, args, cache)
        if args.command == "paper":
            return cmd_paper(conn, args)
        if args.command == "summarize":
            return cmd_summarize(conn, args, cache, reports)
        if args.command == "daily":
            return cmd_daily(conn, args, cache, reports)
        return 2
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())

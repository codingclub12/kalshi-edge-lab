"""Paper-trade log. Records what each model would have done and scores it later.

Nothing in this module (or anywhere in this package) sends an order to any exchange or book.
"""

import sqlite3
from datetime import UTC, datetime

from .safety import DRY_RUN


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def record_gap_trades(conn: sqlite3.Connection, gaps: list[dict]) -> int:
    """One paper trade per flagged market (first time it is flagged), 1 contract at the ask."""
    assert DRY_RUN, "paper log only"
    n = 0
    for g in gaps:
        if not g["flagged"]:
            continue
        model = "nhl_gap_books" if g["edge_vs_books"] is not None else "nhl_gap_model"
        exists = conn.execute(
            "SELECT 1 FROM paper_trades WHERE model = ? AND instrument = ? AND side = 'yes'",
            (model, g["pm_ticker"]),
        ).fetchone()
        if exists:
            continue
        fair = g["book_fair"] if g["book_fair"] is not None else g["model_prob"]
        conn.execute(
            "INSERT INTO paper_trades (created_at, model, instrument, side, entry_price, fee,"
            " fair_prob, units, note) VALUES (?,?,?,?,?,?,?,1,?)",
            (
                _now(),
                model,
                g["pm_ticker"],
                "yes",
                g["pm_ask"],
                g["pm_fee"],
                fair,
                f"{g['game_date']} {g['game']} {g['team']}",
            ),
        )
        n += 1
    conn.commit()
    return n


def settle_market_trades(conn: sqlite3.Connection) -> int:
    """Settle paper trades on prediction-market contracts from stored market results."""
    rows = conn.execute(
        "SELECT p.id, p.side, p.entry_price, p.fee, p.units, m.result FROM paper_trades p"
        " JOIN pm_markets m ON m.ticker = p.instrument"
        " WHERE p.settled_at IS NULL AND m.result IN ('yes','no')"
    ).fetchall()
    for r in rows:
        won = r["result"] == r["side"]
        outcome = 1.0 if won else 0.0
        pnl = r["units"] * (outcome - r["entry_price"] - r["fee"])
        conn.execute(
            "UPDATE paper_trades SET settled_at = ?, outcome = ?, pnl = ? WHERE id = ?",
            (_now(), outcome, pnl, r["id"]),
        )
    conn.commit()
    return len(rows)


def record_stock_targets(
    conn: sqlite3.Connection,
    targets: dict[str, dict[str, float]],
    prices: dict[str, float],
    cost_bps: float = 5.0,
) -> int:
    """Record each strategy's target portfolio when it changes. The previous portfolio is
    closed at today's prices (pnl per unit of capital, minus costs on both legs)."""
    assert DRY_RUN, "paper log only"
    now, n = _now(), 0
    c = cost_bps / 1e4
    for strat, weights in targets.items():
        model = f"stocks_{strat}"
        open_rows = conn.execute(
            "SELECT * FROM paper_trades WHERE model = ? AND settled_at IS NULL", (model,)
        ).fetchall()
        current = {r["instrument"]: round(r["units"], 6) for r in open_rows}
        wanted = {k: round(v, 6) for k, v in weights.items() if v > 0}
        if current == wanted:
            continue
        for r in open_rows:
            exit_px = prices.get(r["instrument"])
            if exit_px is None:
                continue
            ret = exit_px / r["entry_price"] - 1
            conn.execute(
                "UPDATE paper_trades SET settled_at = ?, outcome = ?, pnl = ? WHERE id = ?",
                (now, exit_px, r["units"] * (ret - 2 * c), r["id"]),
            )
        for sym, w in wanted.items():
            conn.execute(
                "INSERT INTO paper_trades (created_at, model, instrument, side, entry_price,"
                " units, note) VALUES (?,?,?,?,?,?,?)",
                (now, model, sym, "long", prices[sym], w, "weight of paper capital"),
            )
            n += 1
    conn.commit()
    return n


def summary(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT model, COUNT(*) AS n, SUM(settled_at IS NOT NULL) AS settled,"
        " SUM(CASE WHEN settled_at IS NOT NULL THEN pnl ELSE 0 END) AS pnl,"
        " SUM(CASE WHEN settled_at IS NOT NULL THEN entry_price * units + fee ELSE 0 END) AS cost,"
        " SUM(CASE WHEN outcome = 1 AND side IN ('yes','no') THEN 1 ELSE 0 END) AS wins"
        " FROM paper_trades GROUP BY model ORDER BY model"
    ).fetchall()
    return [dict(r) for r in rows]


def format_summary(conn: sqlite3.Connection) -> str:
    rows = summary(conn)
    if not rows:
        return "Paper log: empty."
    lines = [
        "Paper log (no real money; one contract or one unit of paper capital per entry)",
        "  model              entries  settled   pnl",
    ]
    for r in rows:
        lines.append(
            f"  {r['model']:<18} {r['n']:>7}  {r['settled'] or 0:>7}  {r['pnl'] or 0:+8.3f}"
        )
    return "\n".join(lines)

"""Prediction-market calibration and a naive edge-tracking backtest.

Question 1 (calibration): when a contract traded at X cents some hours before close, did it
resolve YES about X% of the time?

Question 2 (edge tracking): if you had bought YES at the ask (or NO at 1 - bid) in every
price bucket, paying the taker fee, what would the return have been? This is the classic
favourite-longshot test. A bucket with a positive return in-sample is a hypothesis to test
forward on the paper log, not an edge: with ~20 buckets, one or two will look good by luck.
"""

import math
import sqlite3

from ..fees import taker_fee


def load_snapshots(conn: sqlite3.Connection, hours_before: float, series: list[str] | None):
    q = (
        "SELECT m.ticker, m.series_ticker, m.result, s.yes_bid, s.yes_ask"
        " FROM pm_snapshots s JOIN pm_markets m ON m.ticker = s.ticker"
        " WHERE s.hours_before_close = ? AND m.result IN ('yes','no') AND s.yes_bid IS NOT NULL"
    )
    args: list = [hours_before]
    if series:
        q += f" AND m.series_ticker IN ({','.join('?' * len(series))})"
        args += series
    return conn.execute(q, args).fetchall()


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 1.0
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, c - h), min(1.0, c + h)


def _buy_return(price: float, won: bool) -> tuple[float, float]:
    """(cost, payout) for one contract bought at `price` plus taker fee."""
    fee = taker_fee(price) if 0 < price < 1 else 0.0
    return price + fee, 1.0 if won else 0.0


def calibration_table(rows, width: float = 0.1) -> list[dict]:
    """Bucket by mid price. Returns one dict per non-empty bucket."""
    buckets: dict[int, list] = {}
    for r in rows:
        mid = (r["yes_bid"] + r["yes_ask"]) / 2
        b = min(int(mid / width), int(1 / width) - 1)
        buckets.setdefault(b, []).append((mid, r))
    out = []
    for b in sorted(buckets):
        items = buckets[b]
        n = len(items)
        hits = sum(r["result"] == "yes" for _, r in items)
        lo, hi = wilson(hits, n)
        yes_cost = yes_pay = no_cost = no_pay = 0.0
        for _, r in items:
            c, p = _buy_return(r["yes_ask"], r["result"] == "yes")
            yes_cost, yes_pay = yes_cost + c, yes_pay + p
            c, p = _buy_return(1 - r["yes_bid"], r["result"] == "no")
            no_cost, no_pay = no_cost + c, no_pay + p
        out.append(
            {
                "bucket": f"{b * width:.2f}-{(b + 1) * width:.2f}",
                "n": n,
                "avg_mid": sum(m for m, _ in items) / n,
                "hit_rate": hits / n,
                "ci_low": lo,
                "ci_high": hi,
                "avg_spread": sum(r["yes_ask"] - r["yes_bid"] for _, r in items) / n,
                "roi_buy_yes": (yes_pay - yes_cost) / yes_cost if yes_cost else 0.0,
                "roi_buy_no": (no_pay - no_cost) / no_cost if no_cost else 0.0,
            }
        )
    return out


def summary(rows) -> dict:
    n = len(rows)
    if not n:
        return {"n": 0}
    brier = ll = 0.0
    for r in rows:
        p = min(max((r["yes_bid"] + r["yes_ask"]) / 2, 0.005), 0.995)
        y = 1 if r["result"] == "yes" else 0
        brier += (p - y) ** 2
        ll += -(y * math.log(p) + (1 - y) * math.log(1 - p))
    return {"n": n, "brier": brier / n, "log_loss": ll / n}


def format_report(rows, title: str) -> str:
    s = summary(rows)
    if not s["n"]:
        return f"{title}: no snapshots yet (run `markets-lab pull kalshi` first)."
    lines = [
        f"{title}",
        f"  markets: {s['n']}   Brier (mid): {s['brier']:.4f}   log loss: {s['log_loss']:.4f}",
        "  bucket      n    mid    hit   95% CI         spread  ROI buy YES  ROI buy NO",
    ]
    for b in calibration_table(rows):
        lines.append(
            f"  {b['bucket']}  {b['n']:>4}  {b['avg_mid']:.3f}  {b['hit_rate']:.3f}"
            f"  [{b['ci_low']:.2f}, {b['ci_high']:.2f}]   {b['avg_spread']:.3f}"
            f"   {b['roi_buy_yes']:+7.1%}     {b['roi_buy_no']:+7.1%}"
        )
    lines.append(
        "  ROI is per dollar spent buying 1 contract at the ask plus taker fee, every market in"
        " the bucket. Buckets are in-sample; treat any positive one as a hypothesis only."
    )
    return "\n".join(lines)

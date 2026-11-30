"""Stock baselines with an honest walk-forward backtest.

Strategies (all long-only, no leverage, daily data):
  buy_hold      100% SPY.
  equal_weight  the nine original sector ETFs, rebalanced monthly.
  momentum      cross-sectional: hold the top N sectors by trailing L-month return,
                skipping the most recent month (classic "12-1" style), monthly.
  trend         time-series: SPY when it is above its L-day average, else cash, monthly.
  reversal      short-term mean reversion: hold the N sectors with the worst L-day return,
                rebalanced weekly.

Honesty rules built in:
  * Signals use closes up to day t; trades fill at the close of day t+1 (one-day lag).
  * Every trade pays `cost_bps` per side on traded value; holdings drift between rebalances.
  * Parameters are chosen each January on the previous `train_years` only (walk-forward),
    then frozen for that year. Reported results are the concatenated out-of-sample years.
  * Cash earns 0%. That understates trend's return in high-rate years (T-bills paid 4-5%).
  * No taxes. Sector ETFs that exist today are survivors; not an issue for these nine.
"""

import itertools
import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

SECTORS = ["XLB", "XLE", "XLF", "XLI", "XLK", "XLP", "XLU", "XLV", "XLY"]
GRIDS = {
    "buy_hold": [{}],
    "equal_weight": [{}],
    "momentum": [{"lookback_m": m, "top": n} for m, n in itertools.product((3, 6, 12), (2, 3, 4))],
    "trend": [{"sma": s} for s in (100, 150, 200, 250)],
    "reversal": [{"lookback_d": d, "top": n} for d, n in itertools.product((5, 10, 20), (2, 3))],
}


def month_ends(idx: pd.DatetimeIndex) -> pd.DatetimeIndex:
    s = pd.Series(idx, index=idx)
    return pd.DatetimeIndex(s.groupby([idx.year, idx.month]).max().values)


def week_ends(idx: pd.DatetimeIndex) -> pd.DatetimeIndex:
    s = pd.Series(idx, index=idx)
    iso = idx.isocalendar()
    return pd.DatetimeIndex(s.groupby([iso.year.values, iso.week.values]).max().values)


def target_weights(px: pd.DataFrame, strategy: str, params: dict) -> pd.DataFrame:
    """Target weights on each rebalance date (rows) using prices up to and including it."""
    cols = px.columns
    if strategy == "buy_hold":
        dates = px.index[:1]
        w = pd.DataFrame(0.0, index=dates, columns=cols)
        w["SPY"] = 1.0
        return w
    if strategy == "equal_weight":
        dates = month_ends(px.index)
        w = pd.DataFrame(0.0, index=dates, columns=cols)
        w[SECTORS] = 1 / len(SECTORS)
        return w
    if strategy == "momentum":
        dates = month_ends(px.index)
        monthly = px[SECTORS].reindex(dates)
        lb = params["lookback_m"]
        score = monthly.shift(1) / monthly.shift(lb + 1) - 1  # skip latest month
        w = pd.DataFrame(0.0, index=dates, columns=cols)
        for d, row in score.iterrows():
            row = row.dropna()
            if len(row) >= params["top"]:
                w.loc[d, row.nlargest(params["top"]).index] = 1 / params["top"]
        return w
    if strategy == "trend":
        dates = month_ends(px.index)
        sma = px["SPY"].rolling(params["sma"]).mean()
        w = pd.DataFrame(0.0, index=dates, columns=cols)
        on = (px["SPY"] > sma).reindex(dates) & sma.reindex(dates).notna()
        w.loc[on[on].index, "SPY"] = 1.0
        return w
    if strategy == "reversal":
        dates = week_ends(px.index)
        lb = params["lookback_d"]
        ret = (px[SECTORS] / px[SECTORS].shift(lb) - 1).reindex(dates)
        w = pd.DataFrame(0.0, index=dates, columns=cols)
        for d, row in ret.iterrows():
            row = row.dropna()
            if len(row) >= params["top"]:
                w.loc[d, row.nsmallest(params["top"]).index] = 1 / params["top"]
        return w
    raise ValueError(strategy)


@dataclass
class Result:
    returns: pd.Series  # daily net returns
    turnover: pd.Series  # daily traded value as a fraction of the portfolio
    costs: pd.Series


def simulate(
    px: pd.DataFrame, targets: pd.DataFrame, cost_bps: float = 5.0, lag: int = 1
) -> Result:
    """Daily simulation with drifting holdings. A target decided on day t is traded at the
    close of day t+lag; returns from the next day on reflect the new holdings."""
    px = px.ffill()
    rets = px.pct_change().fillna(0.0).to_numpy()
    idx = px.index
    pos = {d: i for i, d in enumerate(idx)}
    trade_at = {}
    for d, row in targets.iterrows():
        i = pos[d] + lag
        if i < len(idx):
            trade_at[i] = row.to_numpy()
    n_assets = px.shape[1]
    w = np.zeros(n_assets)
    out_r, out_t, out_c = np.zeros(len(idx)), np.zeros(len(idx)), np.zeros(len(idx))
    c = cost_bps / 1e4
    for i in range(len(idx)):
        if i > 0:
            gross = float(w @ rets[i])
            out_r[i] = gross
            grown = w * (1 + rets[i])
            total = 1 + gross
            w = grown / total if total > 0 else grown
        if i in trade_at:
            tgt = np.nan_to_num(trade_at[i])
            turn = float(np.abs(tgt - w).sum())
            out_t[i] = turn
            out_c[i] = turn * c
            out_r[i] -= turn * c
            w = tgt.copy()
    return Result(pd.Series(out_r, idx), pd.Series(out_t, idx), pd.Series(out_c, idx))


def stats(r: pd.Series, turnover: pd.Series | None = None, costs: pd.Series | None = None) -> dict:
    r = r.dropna()
    if len(r) < 2:
        return {}
    years = len(r) / 252
    eq = (1 + r).cumprod()
    cagr = eq.iloc[-1] ** (1 / years) - 1
    vol = r.std() * math.sqrt(252)
    sharpe = r.mean() * 252 / vol if vol > 0 else 0.0
    dd = (eq / eq.cummax() - 1).min()
    out = {"cagr": cagr, "vol": vol, "sharpe": sharpe, "max_dd": dd, "years": years}
    if turnover is not None:
        out["turnover_per_year"] = turnover.loc[r.index].sum() / years
    if costs is not None:
        out["cost_drag_per_year"] = costs.loc[r.index].sum() / years
    return out


def walk_forward(
    px: pd.DataFrame,
    strategy: str,
    start_year: int = 2010,
    train_years: int = 5,
    cost_bps: float = 5.0,
) -> dict:
    """Each January pick the parameter set with the best Sharpe over the previous
    `train_years`, then use it for that calendar year. Returns stats and the chosen params."""
    px = px.dropna(how="all")
    sims = {}
    for i, params in enumerate(GRIDS[strategy]):
        sims[i] = simulate(px, target_weights(px, strategy, params), cost_bps)
    last_year = px.index[-1].year
    pieces, turns, costs, chosen = [], [], [], {}
    for year in range(start_year, last_year + 1):
        tr = slice(f"{year - train_years}-01-01", f"{year - 1}-12-31")
        best = max(sims, key=lambda i: stats(sims[i].returns.loc[tr]).get("sharpe", -9))
        chosen[year] = GRIDS[strategy][best]
        te = slice(f"{year}-01-01", f"{year}-12-31")
        pieces.append(sims[best].returns.loc[te])
        turns.append(sims[best].turnover.loc[te])
        costs.append(sims[best].costs.loc[te])
    r, t, c = pd.concat(pieces), pd.concat(turns), pd.concat(costs)
    return {"strategy": strategy, "stats": stats(r, t, c), "chosen": chosen, "returns": r}


def run_all(px: pd.DataFrame, start_year: int = 2010, cost_bps: float = 5.0) -> dict:
    need = ["SPY", *SECTORS]
    missing = [s for s in need if s not in px.columns]
    if missing:
        raise ValueError(f"missing price history for {missing}; run `markets-lab pull stocks`")
    px = px[need].dropna()
    return {s: walk_forward(px, s, start_year, cost_bps=cost_bps) for s in GRIDS}


def format_results(res: dict, cost_bps: float) -> str:
    any_r = next(iter(res.values()))["returns"]
    lines = [
        f"Stocks walk-forward, out-of-sample {any_r.index[0]:%Y-%m-%d}"
        f" to {any_r.index[-1]:%Y-%m-%d}"
        f", costs {cost_bps:g} bps per side, 1-day execution lag",
        "  strategy      CAGR     vol   Sharpe  max DD  turnover/yr  cost/yr",
    ]
    for name, r in res.items():
        s = r["stats"]
        lines.append(
            f"  {name:<12} {s['cagr']:+6.1%}  {s['vol']:5.1%}   {s['sharpe']:5.2f}"
            f"  {s['max_dd']:6.1%}"
            f"     {s['turnover_per_year']:6.1f}x   {s['cost_drag_per_year']:5.2%}"
        )
    bh = res["buy_hold"]["returns"]
    lines.append("")
    lines.append("  Excess over buy-and-hold SPY, by year:")
    yrs = sorted({d.year for d in bh.index})
    header = "  year  " + "  ".join(f"{n[:8]:>8}" for n in res if n != "buy_hold")
    lines.append(header)
    for y in yrs:
        b = (1 + bh[bh.index.year == y]).prod() - 1
        vals = []
        for n, r in res.items():
            if n == "buy_hold":
                continue
            rr = r["returns"]
            vals.append((1 + rr[rr.index.year == y]).prod() - 1 - b)
        lines.append(f"  {y}  " + "  ".join(f"{v:+8.1%}" for v in vals))
    lines.append("  Sharpe uses a 0% risk-free rate. Parameters were re-picked each January using")
    lines.append("  only the previous 5 years, so these are out-of-sample, but the strategy list")
    lines.append("  itself was chosen with hindsight about what is popular in the literature.")
    return "\n".join(lines)


def current_targets(px: pd.DataFrame, res: dict) -> dict[str, dict[str, float]]:
    """Today's target weights for each strategy, using the params chosen for this year."""
    px = px[["SPY", *SECTORS]].dropna()
    year = px.index[-1].year
    out = {}
    for name, r in res.items():
        params = r["chosen"].get(year) or GRIDS[name][0]
        w = target_weights(px, name, params)
        if name == "buy_hold":
            out[name] = {"SPY": 1.0}
            continue
        last = w.iloc[-1]
        out[name] = {k: float(v) for k, v in last.items() if v > 0}
    return out

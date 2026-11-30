# kalshi-edge-lab

A research lab for prediction markets (Kalshi), sportsbook lines (DraftKings, FanDuel and other
US books, through an odds aggregator) and stocks, using free data first.

**This is research, not advice. Nothing here is a recommendation to bet, trade or invest.**
The tools read public data, run models, backtest them and keep a paper-trade log. There is no
code that places a bet, an order, a deposit or a trade anywhere, and tests check that
(`tests/test_safety.py`). Paper trades are notes in a local database, nothing more.

The repo has two parts:

1. **`markets-lab`** (new): data pulls, three model baselines with backtests, a daily gap
   scan, a paper log and an optional local-AI summary. Described below.
2. **`edge-lab`** (Phase 0, unchanged): a hand-entered paper log for NHL player-prop combos.
   See [Phase 0: combo paper log](#phase-0-combo-paper-log) further down.

Plan, results and caveats: [`docs/2026-11-30-plan.md`](docs/2026-11-30-plan.md). Key handling:
[`docs/SECURITY.md`](docs/SECURITY.md).

## What works now

| Piece | Source | Key needed | Status |
|---|---|---|---|
| Kalshi markets, order books, price history, settled results | Kalshi public market-data API (read-only GETs) | no | working |
| NHL schedule and results, 2021-22 to today | NHL public web API | no | working |
| Daily stock / ETF closes since 2004 | yfinance (Yahoo public chart data) | no | working |
| DraftKings / FanDuel / other US moneylines | The Odds API (aggregator) | yes, free | code + tests ready; needs `ODDS_API_KEY` |
| Local AI daily note | Ollama on this PC | no | working (uses qwen3:8b if installed, else any installed model) |

Results in short (details and caveats in the plan doc): the Kalshi NHL price beats both NHL
models, and every simulated bet on model disagreements lost money after the ask and the fee.
No stock baseline beat buy-and-hold SPY after costs over 2010-2026.

## Setup (Windows, Python 3.12)

```powershell
cd C:\Users\19138\work\kalshi-edge-lab
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev,lab]"
```

All data goes under `data/` (gitignored): `data/markets_lab.sqlite`, an HTTP cache in
`data/cache/`, and text reports in `data/reports/`.

### Optional: sportsbook lines

Sign up for the free plan at https://the-odds-api.com (about 500 credits a month; one daily NHL
pull costs 1 credit). Save the key for your Windows user, never in this repo:

```powershell
[Environment]::SetEnvironmentVariable("ODDS_API_KEY", "<your key>", "User")
```

Open a new terminal afterwards. Without the key, everything else still runs and the gap scan
compares Kalshi with the model only (with a doubled threshold, since the model is weaker than
the books).

### Optional: local AI

Ollama must be running (`%LOCALAPPDATA%\Programs\Ollama`). To use the intended model:
`ollama pull qwen3:8b`. The summary step talks to `localhost` only and refuses any other host.

## Use

```powershell
# 1. Data (first run takes a while: ~2,000 Kalshi price-history requests, cached afterwards)
.venv\Scripts\markets-lab pull kalshi --historical   # NHL, NBA, NFL game markets + archive
.venv\Scripts\markets-lab pull nhl
.venv\Scripts\markets-lab pull stocks
.venv\Scripts\markets-lab pull odds                  # needs ODDS_API_KEY

# 2. Backtests (each also writes data\reports\<date>-<name>.txt)
.venv\Scripts\markets-lab backtest kalshi    # calibration + favourite-longshot ROI table
.venv\Scripts\markets-lab backtest nhl       # walk-forward Elo/Poisson, then model vs Kalshi
.venv\Scripts\markets-lab backtest stocks    # walk-forward momentum/trend/reversal vs SPY

# 3. Live
.venv\Scripts\markets-lab gaps --all         # Kalshi ask+fee vs book consensus and model
.venv\Scripts\markets-lab paper              # settle and summarise the paper log
.venv\Scripts\markets-lab summarize          # local-AI note on the latest gaps

# Everything above in one go (what the scheduled job runs)
.venv\Scripts\markets-lab daily --ai
```

### The models

- **Sports (NHL).** American odds to implied probability; vig removal (power method by
  default, multiplicative also available); consensus fair line averaged across books; gap =
  fair probability minus (Kalshi ask + taker fee). Baselines: Elo (margin-of-victory scaled,
  between-season regression, K and home edge re-fit each season on earlier seasons only) and
  a Poisson goals model with decayed team strengths. Backtested walk-forward over four NHL
  seasons and against about 2,000 Kalshi game markets with pre-game prices.
- **Kalshi calibration.** For settled game markets, the price 6 hours before close against
  the outcome, by 10-cent bucket, with Wilson intervals, Brier and log loss, and the return
  from buying YES at the ask or NO at 1 - bid in every bucket, fees included.
- **Stocks.** SPY buy-and-hold, equal-weight sectors, 12-1 style sector momentum, a 200-day
  style trend filter, and short-term sector reversal. One-day execution lag, 5 bps per side,
  drifting holdings, parameters re-picked each January from the previous five years only.

Every model has a backtest command and writes to the paper log (`paper_trades` table) from
the daily run: flagged Kalshi gaps as one-contract paper entries, settled from Kalshi results;
stock strategies as paper portfolios, closed out when the target changes.

## Run it every day

`scripts\daily.ps1` runs `markets-lab daily` and appends to `data\logs\daily-<date>.log`.
To schedule it (this repo does not create the task for you), run once in PowerShell:

```powershell
schtasks /Create /TN "markets-lab daily" /SC DAILY /ST 11:30 /TR "powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\19138\work\kalshi-edge-lab\scripts\daily.ps1 -Ai"
```

11:30 local time is after US stock closes are in for the previous day and before most NHL
puck drops. Remove it with `schtasks /Delete /TN "markets-lab daily" /F`.

## Development

```powershell
.venv\Scripts\ruff check .
.venv\Scripts\ruff format --check .
.venv\Scripts\python -m pytest
.venv\Scripts\python scripts\check_repo_hygiene.py
```

Tests are offline: Kalshi, NHL and odds responses come from fixtures or synthetic data.

A pre-commit config is included (`pre-commit install` if you use pre-commit). It runs the
hygiene check, which blocks key-shaped strings and anything under `data/` or `logs/`, plus
ruff. CI runs the same checks.

---

## Phase 0: combo paper log

The original question: when a Kalshi combo-builder price on a correlated NHL player-prop
combo looks better than FanDuel's same-game-parlay price, is there a repeatable edge once you
use the price you could actually execute?

The early evidence is thin (17 $1 copies, 3 wins and 14 losses, +$6.68, which is well within
what luck produces).

- It records priced combos in a local SQLite file (`data/edge_lab.sqlite`).
- It settles them from the free public NHL stats API once games finish.
- It prints a calibration report.
- `DRY_RUN` is `True` and `MAX_STAKE_USD` is `1` in `src/kalshi_edge_lab/safety.py`.

The edge is judged on the executable (RFQ) price plus the taker fee, compared with an estimated
true probability. It is not judged on a ratio to FanDuel, because the builder price shown on
screen and the price the API quotes can differ, and only the second one is what you would pay.

See `docs/PLAN.md` for the Phase 0 to 3 outline.

### Use

Log a priced combo. Prices are dollars per $1 contract; the builder payout is the total return
divided by stake at a $20 stake.

```
edge-lab log --date 2026-11-01 --game TOR@BOS --team TOR \
  --leg "Auston Matthews:2" --leg "Mitch Marner:2" --leg "John Tavares:2" \
  --builder-payout 32.5 --rfq-yes 0.034 --rfq-no-bid 0.95 \
  --fanduel-american +3500 \
  --other-book "dk:Auston Matthews:2:+250" \
  --notes "line 1, home back-to-back"
```

`Player Name:2` means 2 or more points. The taker fee per contract is computed as
`0.07 x price x (1 - price)` and stored with the row.

Other commands:

```
edge-lab list                       # everything logged, with status and result
edge-lab status 12 expired          # priced | bought | expired | ungateable
edge-lab record-buy --combo 12 --stake 1 --fill-price 0.04 --contracts 25
edge-lab settle                     # settle every due combo from NHL box scores
edge-lab settle --combo 12
edge-lab report                     # calibration report
```

`record-buy` only writes down a purchase you made yourself somewhere else. It refuses stakes
above `MAX_STAKE_USD`.

`settle` also covers `ungateable` combos, so you can compare them with the gated ones.

`settle` needs the network (the public NHL stats API). A combo is a win only if every leg's
player has at least the stated points. If any leg missed, it is a loss. If a player is not in
the box score and nothing else missed, the combo is left open for you to look at, because a
scratched player may mean a voided leg rather than a loss.

### The report

For settled combos that have an executable price, the report shows actual hits against the hits
expected at that price, ROI per contract at price plus fee, and how likely a result that far
from the price would be by luck alone (exact Poisson-binomial, with the plain Poisson
approximation beside it). That luck figure is not the chance an edge exists. The report also
states the sample size against a target of 200 or more settled combos; below that, treat every
number as noise.

## License

MIT. See `LICENSE`.

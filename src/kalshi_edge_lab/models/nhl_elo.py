"""NHL baselines: Elo and a Poisson goals model, evaluated walk-forward.

Both predict P(home team wins), overtime and shootout included, which is how Kalshi's NHL
game markets and sportsbook moneylines settle.

Walk-forward means every prediction uses only games finished before it. Parameters are
chosen on earlier seasons and then frozen for the season being scored.
"""

import math
from collections import defaultdict
from dataclasses import dataclass, field


@dataclass
class EloParams:
    k: float = 6.0
    home_adv: float = 45.0
    regress: float = 0.35  # share pulled back to the mean between seasons
    mov: bool = True  # scale updates by goal margin


@dataclass
class Elo:
    params: EloParams = field(default_factory=EloParams)
    ratings: dict = field(default_factory=lambda: defaultdict(lambda: 1500.0))
    season: int | None = None

    def _new_season(self, season: int) -> None:
        if self.season is not None and season != self.season:
            for t in list(self.ratings):
                self.ratings[t] = 1500 + (1 - self.params.regress) * (self.ratings[t] - 1500)
        self.season = season

    def prob_home(self, home: str, away: str) -> float:
        diff = self.ratings[home] + self.params.home_adv - self.ratings[away]
        return 1 / (1 + 10 ** (-diff / 400))

    def update(self, g: dict) -> float:
        """Predict, then learn from the result. Returns the pre-game prediction."""
        self._new_season(g["season"])
        p = self.prob_home(g["home"], g["away"])
        home_won = g["home_score"] > g["away_score"]
        margin = abs(g["home_score"] - g["away_score"])
        mult = 1.0
        if self.params.mov:
            # Shootout and OT wins are 1-goal games; damp blowouts with a log.
            elo_diff = (self.ratings[g["home"]] + self.params.home_adv) - self.ratings[g["away"]]
            winner_diff = elo_diff if home_won else -elo_diff
            mult = math.log(margin + 1) * 2.2 / (winner_diff * 0.001 + 2.2)
        delta = self.params.k * mult * ((1.0 if home_won else 0.0) - p)
        self.ratings[g["home"]] += delta
        self.ratings[g["away"]] -= delta
        return p


@dataclass
class PoissonParams:
    half_life_games: float = 30.0  # exponential decay of team form, in team games
    prior_games: float = 10.0  # shrink toward league average
    ot_home_share: float = 0.52  # share of tied-after-regulation games the home team wins


class PoissonGoals:
    """Each team gets attack and defence strengths from decayed goals for and against.
    Expected goals: home = league_home_rate * att_home * def_away, likewise for away.
    Regulation result from two independent Poissons; ties are split by ot_home_share.

    Final scores include the OT or shootout winner's extra goal; we take 1 goal off the
    winner of games that went past regulation so strengths reflect regulation scoring.
    """

    def __init__(self, params: PoissonParams | None = None):
        self.p = params or PoissonParams()
        self.decay = 0.5 ** (1 / self.p.half_life_games)
        self.gf = defaultdict(float)
        self.ga = defaultdict(float)
        self.n = defaultdict(float)
        self.home_goals = 3.0 * 50
        self.away_goals = 2.8 * 50
        self.games = 50.0

    def _rates(self, home: str, away: str) -> tuple[float, float]:
        lg = (self.home_goals + self.away_goals) / (2 * self.games)
        pg = self.p.prior_games

        def att(t):
            return (self.gf[t] + pg * lg) / (self.n[t] + pg) / lg

        def dfn(t):
            return (self.ga[t] + pg * lg) / (self.n[t] + pg) / lg

        lam_h = self.home_goals / self.games * att(home) * dfn(away)
        lam_a = self.away_goals / self.games * att(away) * dfn(home)
        return lam_h, lam_a

    @staticmethod
    def _pmf(lam: float, kmax: int = 15) -> list[float]:
        out = [math.exp(-lam)]
        for k in range(1, kmax + 1):
            out.append(out[-1] * lam / k)
        return out

    def prob_home(self, home: str, away: str) -> float:
        lam_h, lam_a = self._rates(home, away)
        ph, pa = self._pmf(lam_h), self._pmf(lam_a)
        win = sum(ph[i] * pa[j] for i in range(len(ph)) for j in range(len(pa)) if i > j)
        tie = sum(ph[i] * pa[i] for i in range(len(ph)))
        return win + tie * self.p.ot_home_share

    def update(self, g: dict) -> float:
        p = self.prob_home(g["home"], g["away"])
        hs, as_ = g["home_score"], g["away_score"]
        if g.get("last_period") in ("OT", "SO"):
            if hs > as_:
                hs -= 1
            else:
                as_ -= 1
        for t, f, a in ((g["home"], hs, as_), (g["away"], as_, hs)):
            self.gf[t] = self.gf[t] * self.decay + f
            self.ga[t] = self.ga[t] * self.decay + a
            self.n[t] = self.n[t] * self.decay + 1
        d = 0.999
        self.home_goals = self.home_goals * d + hs
        self.away_goals = self.away_goals * d + as_
        self.games = self.games * d + 1
        return p


def log_loss(p: float, y: int) -> float:
    p = min(max(p, 1e-6), 1 - 1e-6)
    return -(y * math.log(p) + (1 - y) * math.log(1 - p))


def score(preds: list[tuple[float, int]]) -> dict:
    n = len(preds)
    if not n:
        return {"n": 0}
    return {
        "n": n,
        "log_loss": sum(log_loss(p, y) for p, y in preds) / n,
        "brier": sum((p - y) ** 2 for p, y in preds) / n,
        "accuracy": sum((p > 0.5) == (y == 1) for p, y in preds) / n,
    }


def run(model, games: list[dict]) -> list[tuple[dict, float]]:
    """Feed finished games in time order; returns (game, pre-game P(home))."""
    return [(g, model.update(g)) for g in games]


def walk_forward(games: list[dict], eval_seasons: list[int]) -> dict:
    """Score Elo, Poisson, a 50/50 blend, and a home-rate baseline on each eval season.

    Elo's K and home advantage are picked by grid search on all seasons before the eval
    season (the first season is burn-in only). The home-rate baseline predicts the home win
    rate of prior seasons for every game.
    """
    games = sorted(games, key=lambda g: (g["game_date"], g["game_id"]))
    out = {}
    for season in eval_seasons:
        train = [g for g in games if g["season"] < season]
        test_ids = {g["game_id"] for g in games if g["season"] == season}
        if not train or not test_ids:
            continue
        best, best_ll = None, float("inf")
        train_seasons = sorted({g["season"] for g in train})
        for k in (4, 6, 8, 10, 12):
            for ha in (20, 35, 50, 65):
                elo = Elo(EloParams(k=k, home_adv=ha))
                preds = [
                    (p, int(g["home_score"] > g["away_score"]))
                    for g, p in run(elo, train)
                    if g["season"] != train_seasons[0]
                ]
                ll = score(preds).get("log_loss", float("inf"))
                if ll < best_ll:
                    best, best_ll = (k, ha), ll
        upto = [g for g in games if g["season"] <= season]
        elo_preds = run(Elo(EloParams(k=best[0], home_adv=best[1])), upto)
        poi_preds = run(PoissonGoals(), upto)
        home_rate = sum(g["home_score"] > g["away_score"] for g in train) / len(train)
        res = defaultdict(list)
        for (g, pe), (_, pp) in zip(elo_preds, poi_preds, strict=True):
            if g["game_id"] not in test_ids:
                continue
            y = int(g["home_score"] > g["away_score"])
            res["elo"].append((pe, y))
            res["poisson"].append((pp, y))
            res["blend"].append(((pe + pp) / 2, y))
            res["home_rate"].append((home_rate, y))
        out[season] = {
            "elo_params": {"k": best[0], "home_adv": best[1]},
            **{name: score(v) for name, v in res.items()},
        }
    return out


def current_models(
    games: list[dict], k: float = 6, home_adv: float = 35
) -> tuple[Elo, PoissonGoals]:
    """Elo and Poisson models trained on every finished game, ready for upcoming games."""
    games = sorted(games, key=lambda g: (g["game_date"], g["game_id"]))
    elo, poi = Elo(EloParams(k=k, home_adv=home_adv)), PoissonGoals()
    run(elo, games)
    run(poi, games)
    return elo, poi

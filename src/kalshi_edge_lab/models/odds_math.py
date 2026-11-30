"""Odds conversions, vig removal and a consensus fair line across books."""

from collections import defaultdict
from statistics import mean, median


def american_to_prob(american: int | float) -> float:
    """Implied probability including the book's margin. +150 -> 0.4, -150 -> 0.6."""
    a = float(american)
    if -100 < a < 100:
        raise ValueError(f"American odds must be <= -100 or >= +100, got {american}")
    return 100 / (a + 100) if a > 0 else -a / (-a + 100)


def prob_to_american(p: float) -> int:
    if not 0 < p < 1:
        raise ValueError(f"probability must be in (0, 1), got {p}")
    return round(-100 * p / (1 - p)) if p >= 0.5 else round(100 * (1 - p) / p)


def overround(probs: list[float]) -> float:
    """Sum of implied probabilities minus 1: the book's built-in margin (vig)."""
    return sum(probs) - 1


def devig_multiplicative(probs: list[float]) -> list[float]:
    """Scale implied probabilities so they sum to 1. Simple and the usual default."""
    s = sum(probs)
    return [p / s for p in probs]


def devig_power(probs: list[float], tol: float = 1e-10) -> list[float]:
    """Find k with sum(p_i ** k) = 1. Takes more margin off longshots than favourites,
    which matches the favourite-longshot bias better than the multiplicative method."""
    lo, hi = 1.0, 10.0
    if sum(probs) <= 1:
        return devig_multiplicative(probs)
    for _ in range(200):
        k = (lo + hi) / 2
        s = sum(p**k for p in probs)
        if abs(s - 1) < tol:
            break
        if s > 1:
            lo = k
        else:
            hi = k
    return [p**k for p in probs]


DEVIG = {"multiplicative": devig_multiplicative, "power": devig_power}


def consensus(
    lines: list[dict], method: str = "power", agg: str = "mean"
) -> dict[str, dict[str, float]]:
    """Consensus fair probability per outcome for one event.

    `lines` are dicts with keys book, outcome, american (one row per book per outcome).
    Books that do not quote every outcome are skipped. Returns
    {outcome: {"fair": p, "n_books": n, "best_american": a, "avg_vig": v}}.
    """
    by_book: dict[str, dict[str, int]] = defaultdict(dict)
    for ln in lines:
        by_book[ln["book"]][ln["outcome"]] = ln["american"]
    outcomes = sorted({ln["outcome"] for ln in lines})
    fair: dict[str, list[float]] = defaultdict(list)
    vigs, best = [], {}
    for prices in by_book.values():
        if set(prices) != set(outcomes):
            continue
        implied = [american_to_prob(prices[o]) for o in outcomes]
        vigs.append(overround(implied))
        for o, p in zip(outcomes, DEVIG[method](implied), strict=True):
            fair[o].append(p)
        for o in outcomes:
            if o not in best or american_to_prob(prices[o]) < american_to_prob(best[o]):
                best[o] = prices[o]
    combine = mean if agg == "mean" else median
    out = {}
    for o in outcomes:
        if fair[o]:
            out[o] = {
                "fair": combine(fair[o]),
                "n_books": len(fair[o]),
                "best_american": best[o],
                "avg_vig": mean(vigs),
            }
    # Re-normalise after averaging so the outcomes still sum to 1.
    total = sum(v["fair"] for v in out.values())
    for v in out.values():
        v["fair"] /= total
    return out

"""Score options, pick badges and mark the Pareto front (fare vs total time)."""

from __future__ import annotations

from optiport.models import Badges, Optimize, RideOption

WEIGHTS: dict[Optimize, tuple[float, float, float]] = {
    # Strict modes: ties are broken by the other metric in rank().
    Optimize.cheapest: (1.0, 0.0, 0.0),
    Optimize.fastest: (0.0, 1.0, 0.0),
    Optimize.balanced: (0.45, 0.45, 0.10),
}


def _norm(values: list[float]) -> list[float]:
    lo, hi = min(values), max(values)
    if hi - lo < 1e-9:
        return [0.0 for _ in values]
    return [(v - lo) / (hi - lo) for v in values]


def score(options: list[RideOption], mode: Optimize) -> list[float]:
    if not options:
        return []
    wc, wt, wq = WEIGHTS[mode]
    cost = _norm([o.fare_estimate for o in options])
    time = _norm([o.total_time_min for o in options])
    return [round(wc * c + wt * t + wq * (1 - o.confidence), 4) for o, c, t in zip(options, cost, time)]


def mark_pareto(options: list[RideOption]) -> None:
    for o in options:
        o.pareto = not any(
            (p.fare_estimate <= o.fare_estimate and p.total_time_min <= o.total_time_min)
            and (p.fare_estimate < o.fare_estimate or p.total_time_min < o.total_time_min)
            for p in options
        )


def rank(options: list[RideOption], mode: Optimize) -> tuple[list[RideOption], Badges]:
    if not options:
        return [], Badges()
    for o, s in zip(options, score(options, mode)):
        o.score = s
    mark_pareto(options)
    balanced = dict(zip((o.id for o in options), score(options, Optimize.balanced)))
    if mode == Optimize.fastest:
        ranked = sorted(options, key=lambda o: (o.score, o.total_time_min, o.fare_estimate))
    else:
        ranked = sorted(options, key=lambda o: (o.score, o.fare_estimate, o.total_time_min))
    badges = Badges(
        cheapest=min(options, key=lambda o: (o.fare_estimate, o.total_time_min)).id,
        fastest=min(options, key=lambda o: (o.total_time_min, o.fare_estimate)).id,
        best_value=min(options, key=lambda o: (balanced[o.id], o.fare_estimate)).id,
    )
    return ranked, badges

"""Metric formulas and report aggregation.

Definitions used throughout (and in the report):

* Cost per accepted answer = all spend for a model on the evaluated set,
  including failed calls and retries, divided by the number of answers a
  reviewer marked acceptable.  Undefined (``None``) when there are zero
  accepted answers.
* Disagreement rate = pairs marked materially different / reviewed pairs.
* Slow tail = p95 latency and the mean of the slowest 5% of calls.  Timeouts
  are included and censored at the configured timeout.
"""

from __future__ import annotations

import math
import random
from statistics import mean
from typing import Any, Iterable, Sequence

from .pricing import PriceTable
from .review import DIFFERENT, side_acceptability
from .settings import Settings
from .storage import Storage


# ---- pure formulas ---------------------------------------------------
def percentile_nearest_rank(values: Sequence[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(float(v) for v in values)
    if percentile <= 0:
        return ordered[0]
    if percentile >= 100:
        return ordered[-1]
    rank = math.ceil((percentile / 100.0) * len(ordered))
    return ordered[min(len(ordered) - 1, max(0, rank - 1))]


def p95(values: Sequence[float]) -> float | None:
    return percentile_nearest_rank(values, 95)


def slow_tail_mean(values: Sequence[float], fraction: float = 0.05) -> float | None:
    if not values:
        return None
    ordered = sorted(float(v) for v in values)
    count = max(1, math.ceil(len(ordered) * fraction))
    return mean(ordered[-count:])


def cost_per_accepted(spend_usd: float, accepted_answers: int) -> float | None:
    if accepted_answers <= 0:
        return None
    return round(spend_usd / accepted_answers, 6)


def disagreement_rate(materially_different: int, reviewed_pairs: int) -> float | None:
    if reviewed_pairs <= 0:
        return None
    return round(materially_different / reviewed_pairs, 6)


def bootstrap_mean_ci(
    values: Sequence[float],
    *,
    samples: int = 2000,
    ci_level: float = 0.95,
    seed: int = 11,
) -> tuple[float | None, float | None]:
    if not values:
        return None, None
    rng = random.Random(seed)
    n = len(values)
    means = []
    for _ in range(samples):
        total = 0.0
        for _ in range(n):
            total += values[rng.randrange(n)]
        means.append(total / n)
    means.sort()

    def quantile(q: float) -> float:
        index = min(len(means) - 1, max(0, int(round(q * (len(means) - 1)))))
        return means[index]

    alpha = (1.0 - ci_level) / 2.0
    return round(quantile(alpha), 6), round(quantile(1.0 - alpha), 6)


# ---- aggregation -----------------------------------------------------
def _call_latencies(calls: Iterable[dict[str, Any]]) -> list[float]:
    return [float(call["latency_ms"]) for call in calls]


def _model_block(
    *,
    model: str,
    role: str,
    calls: list[dict[str, Any]],
    accepted: int,
) -> dict[str, Any]:
    spend = round(sum(float(call["cost_usd"]) for call in calls), 6)
    latencies = _call_latencies(calls)
    ok = sum(1 for call in calls if call["status"] == "ok")
    timeouts = sum(1 for call in calls if int(call["timed_out"]) == 1)
    failed = len(calls) - ok
    cpa = cost_per_accepted(spend, accepted)
    return {
        "model": model,
        "role": role,
        "calls": len(calls),
        "ok": ok,
        "failed": failed,
        "timeouts": timeouts,
        "failure_rate": round(failed / len(calls), 6) if calls else None,
        "spend_usd": spend,
        "accepted_answers": accepted,
        "cost_per_accepted_usd": cpa,
        "cost_per_accepted_note": (
            "undefined: zero accepted answers" if cpa is None else "defined"
        ),
        "latency_ms": {
            "p95": p95(latencies),
            "mean_slowest_5pct": slow_tail_mean(latencies),
            "mean": round(mean(latencies), 3) if latencies else None,
            "max": max(latencies) if latencies else None,
        },
    }


def build_metrics(
    storage: Storage,
    settings: Settings,
    price_table: PriceTable,
    run_id: str,
    *,
    task_type: str | None = None,
) -> dict[str, Any]:
    requests = storage.list_requests(run_id)
    evaluated = {
        request["id"]
        for request in requests
        if request["sampling_decision"] == "sampled"
        and (task_type is None or request["task_type"] == task_type)
    }
    calls = [call for call in storage.list_calls(run_id) if call["request_id"] in evaluated]
    production_calls = [call for call in calls if call["role"] == "production"]
    candidate_calls = [call for call in calls if call["role"] == "candidate"]

    pairs = [
        pair
        for pair in storage.list_pairs(run_id)
        if task_type is None or pair["task_type"] == task_type
    ]
    reviewed = [
        pair for pair in storage.reviewed_pairs(run_id) if task_type is None or pair["task_type"] == task_type
    ]

    production_accepted = 0
    candidate_accepted = 0
    materially_different = 0
    deltas: list[float] = []
    wins = ties = losses = 0
    per_task: dict[str, dict[str, Any]] = {}

    for pair in reviewed:
        production_ok, candidate_ok = side_acceptability(pair, pair)
        production_accepted += int(production_ok)
        candidate_accepted += int(candidate_ok)
        delta = int(candidate_ok) - int(production_ok)
        deltas.append(float(delta))
        if delta > 0:
            wins += 1
        elif delta < 0:
            losses += 1
        else:
            ties += 1
        if pair["same_or_different"] == DIFFERENT:
            materially_different += 1
        block = per_task.setdefault(
            pair["task_type"],
            {
                "pairs": 0,
                "reviewed": 0,
                "materially_different": 0,
                "production_accepted": 0,
                "candidate_accepted": 0,
                "deltas": [],
            },
        )
        block["reviewed"] += 1
        block["materially_different"] += int(pair["same_or_different"] == DIFFERENT)
        block["production_accepted"] += int(production_ok)
        block["candidate_accepted"] += int(candidate_ok)
        block["deltas"].append(delta)

    for pair in pairs:
        block = per_task.setdefault(
            pair["task_type"],
            {
                "pairs": 0,
                "reviewed": 0,
                "materially_different": 0,
                "production_accepted": 0,
                "candidate_accepted": 0,
                "deltas": [],
            },
        )
        block["pairs"] += 1

    for block in per_task.values():
        block["disagreement_rate"] = disagreement_rate(
            block["materially_different"], block["reviewed"]
        )
        block["mean_delta"] = round(mean(block.pop("deltas")), 6) if block["reviewed"] else None

    ci_low, ci_high = bootstrap_mean_ci(
        deltas,
        samples=settings.decision.bootstrap_samples,
        ci_level=settings.decision.ci_level,
        seed=settings.decision.seed,
    )

    human_reviews = sum(1 for pair in reviewed if pair.get("reviewer_kind") == "human")
    judge_reviews = sum(1 for pair in reviewed if pair.get("reviewer_kind") == "judge")
    reviewer_cost = round(human_reviews * settings.review.reviewer_cost_per_review, 6)
    judge_cost = round(judge_reviews * settings.review.judge_cost_per_answer * 2, 6)

    production_block = _model_block(
        model=settings.production_model,
        role="production",
        calls=production_calls,
        accepted=production_accepted,
    )
    candidate_block = _model_block(
        model=settings.candidate_model,
        role="candidate",
        calls=candidate_calls,
        accepted=candidate_accepted,
    )

    return {
        "run_id": run_id,
        "task_type_filter": task_type,
        "evaluated_requests": len(evaluated),
        "production": production_block,
        "candidate": candidate_block,
        "pairs": {
            "created": len(pairs),
            "reviewed": len(reviewed),
            "materially_different": materially_different,
            "disagreement_rate": disagreement_rate(materially_different, len(reviewed)),
            "per_task_type": per_task,
        },
        "paired_comparison": {
            "n_pairs": len(deltas),
            "mean_acceptability_delta": round(mean(deltas), 6) if deltas else None,
            "bootstrap_ci": {
                "low": ci_low,
                "high": ci_high,
                "level": settings.decision.ci_level,
                "samples": settings.decision.bootstrap_samples,
                "seed": settings.decision.seed,
            },
            "candidate_wins": wins,
            "ties": ties,
            "candidate_losses": losses,
        },
        "review_costs": {
            "reviewer_usd": reviewer_cost,
            "judge_usd": judge_cost,
            "total_usd": round(reviewer_cost + judge_cost, 6),
            "human_reviews": human_reviews,
            "judge_reviews": judge_reviews,
            "note": "Reviewer/judge cost is reported separately from model spend.",
        },
        "price_table": {
            "version": price_table.version,
            "sha256": price_table.sha256(),
            "currency": price_table.currency,
        },
        "caveat": (
            "Fake-provider results prove the pipeline, not real model quality. "
            "Use a configured provider adapter and human reviewers for a real decision."
        ),
    }

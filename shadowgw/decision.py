"""Pre-registered REPLACE / DO NOT REPLACE / INSUFFICIENT EVIDENCE rules."""

from __future__ import annotations

from typing import Any

from .settings import DecisionThresholds

REPLACE = "REPLACE"
DO_NOT_REPLACE = "DO NOT REPLACE"
INSUFFICIENT = "INSUFFICIENT EVIDENCE"


def decide(metrics: dict[str, Any], thresholds: DecisionThresholds) -> dict[str, Any]:
    pairs = metrics["pairs"]
    production = metrics["production"]
    candidate = metrics["candidate"]
    comparison = metrics["paired_comparison"]
    ci = comparison["bootstrap_ci"]

    reviewed = int(pairs["reviewed"])
    per_task = pairs["per_task_type"]
    missing_task_types = [
        task
        for task in thresholds.required_task_types
        if int(per_task.get(task, {}).get("reviewed", 0)) < thresholds.min_pairs_per_task_type
    ]

    prod_cpa = production["cost_per_accepted_usd"]
    cand_cpa = candidate["cost_per_accepted_usd"]
    cost_ratio = (
        round(cand_cpa / prod_cpa, 6)
        if cand_cpa is not None and prod_cpa not in (None, 0)
        else None
    )
    prod_p95 = production["latency_ms"]["p95"]
    cand_p95 = candidate["latency_ms"]["p95"]
    latency_ratio = (
        round(cand_p95 / prod_p95, 6)
        if cand_p95 is not None and prod_p95 not in (None, 0)
        else None
    )
    disagreement = pairs["disagreement_rate"]
    candidate_failure = candidate["failure_rate"]

    checks = {
        "reviewed_pairs": {
            "value": reviewed,
            "threshold": thresholds.min_reviewed_pairs,
            "pass": reviewed >= thresholds.min_reviewed_pairs,
        },
        "per_task_type_minimum": {
            "value": {
                task: int(per_task.get(task, {}).get("reviewed", 0))
                for task in thresholds.required_task_types
            },
            "threshold": thresholds.min_pairs_per_task_type,
            "missing": missing_task_types,
            "pass": not missing_task_types,
        },
        "disagreement_rate": {
            "value": disagreement,
            "threshold": thresholds.max_disagreement_rate,
            "pass": disagreement is not None and disagreement <= thresholds.max_disagreement_rate,
        },
        "candidate_failure_rate": {
            "value": candidate_failure,
            "threshold": thresholds.max_candidate_failure_rate,
            "pass": candidate_failure is not None
            and candidate_failure <= thresholds.max_candidate_failure_rate,
        },
        "quality_not_worse": {
            "ci_low": ci["low"],
            "ci_high": ci["high"],
            "noninferiority_margin": thresholds.noninferiority_margin,
            "pass": ci["high"] is not None and ci["high"] >= 0,
        },
        "quality_noninferior": {
            "ci_low": ci["low"],
            "noninferiority_margin": thresholds.noninferiority_margin,
            "pass": ci["low"] is not None
            and ci["low"] >= -thresholds.noninferiority_margin,
        },
        "cost_ratio": {
            "value": cost_ratio,
            "threshold": thresholds.max_cost_ratio,
            "pass": cost_ratio is not None and cost_ratio <= thresholds.max_cost_ratio,
        },
        "p95_latency_ratio": {
            "value": latency_ratio,
            "threshold": thresholds.max_p95_latency_ratio,
            "pass": latency_ratio is not None
            and latency_ratio <= thresholds.max_p95_latency_ratio,
        },
    }

    reasons: list[str] = []
    if not checks["reviewed_pairs"]["pass"]:
        reasons.append("not enough reviewed pairs")
    if missing_task_types:
        reasons.append("not enough reviewed pairs for task types: " + ", ".join(missing_task_types))
    if not checks["disagreement_rate"]["pass"] and disagreement is not None:
        reasons.append("disagreement rate above threshold")
    if not checks["candidate_failure_rate"]["pass"] and candidate_failure is not None:
        reasons.append("candidate failure rate above threshold")
    if checks["quality_not_worse"]["pass"] is False:
        reasons.append("candidate quality is worse (bootstrap CI entirely below zero)")
    if not checks["cost_ratio"]["pass"] and cand_cpa is not None:
        reasons.append("candidate cost per accepted answer is not low enough")
    if not checks["p95_latency_ratio"]["pass"] and latency_ratio is not None:
        reasons.append("candidate p95 latency is too high")

    if not checks["reviewed_pairs"]["pass"] or missing_task_types:
        decision = INSUFFICIENT
    elif disagreement is not None and not checks["disagreement_rate"]["pass"]:
        decision = DO_NOT_REPLACE
    elif candidate_failure is not None and not checks["candidate_failure_rate"]["pass"]:
        decision = DO_NOT_REPLACE
    elif cand_cpa is None:
        decision = DO_NOT_REPLACE
        reasons.append("candidate has zero accepted answers")
    elif prod_cpa is None:
        decision = INSUFFICIENT
        reasons.append("production has zero accepted answers, so the cost ratio is undefined")
    elif ci["high"] is not None and ci["high"] < 0:
        decision = DO_NOT_REPLACE
    elif not checks["cost_ratio"]["pass"]:
        decision = DO_NOT_REPLACE
    elif not checks["p95_latency_ratio"]["pass"]:
        decision = DO_NOT_REPLACE
    elif checks["quality_noninferior"]["pass"]:
        decision = REPLACE
        reasons.append("quality noninferior, cheaper, and latency within budget")
    else:
        decision = INSUFFICIENT
        reasons.append("quality CI is too wide to establish noninferiority")

    return {
        "decision": decision,
        "reasons": reasons,
        "checks": checks,
        "thresholds": thresholds.canonical(),
        "thresholds_sha256": thresholds.sha256(),
        "note": "Thresholds were fixed before the run and are hashed into this report.",
    }

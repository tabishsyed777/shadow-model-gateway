from __future__ import annotations

from dataclasses import replace

from shadowgw.decision import DO_NOT_REPLACE, INSUFFICIENT, REPLACE, decide
from shadowgw.settings import DecisionThresholds

TASKS = ("qa", "summarization", "extraction", "tool_use", "adversarial_pii")


def base_metrics(**overrides):
    metrics = {
        "production": {
            "cost_per_accepted_usd": 1.0,
            "latency_ms": {"p95": 10.0},
            "failure_rate": 0.0,
        },
        "candidate": {
            "cost_per_accepted_usd": 0.5,
            "latency_ms": {"p95": 12.0},
            "failure_rate": 0.0,
        },
        "pairs": {
            "reviewed": 200,
            "disagreement_rate": 0.1,
            "per_task_type": {task: {"reviewed": 20} for task in TASKS},
        },
        "paired_comparison": {
            "bootstrap_ci": {"low": 0.01, "high": 0.08, "level": 0.95},
        },
    }
    metrics.update(overrides)
    return metrics


def test_replace_when_noninferior_cheaper_and_fast_enough() -> None:
    result = decide(base_metrics(), DecisionThresholds())
    assert result["decision"] == REPLACE
    assert result["checks"]["cost_ratio"]["pass"]


def test_do_not_replace_when_candidate_worse() -> None:
    metrics = base_metrics()
    metrics["paired_comparison"] = {"bootstrap_ci": {"low": -0.2, "high": -0.01}}
    result = decide(metrics, DecisionThresholds())
    assert result["decision"] == DO_NOT_REPLACE


def test_insufficient_with_too_few_pairs() -> None:
    metrics = base_metrics()
    metrics["pairs"] = {"reviewed": 10, "disagreement_rate": 0.1, "per_task_type": {}}
    result = decide(metrics, DecisionThresholds())
    assert result["decision"] == INSUFFICIENT


def test_insufficient_when_task_type_missing() -> None:
    metrics = base_metrics()
    metrics["pairs"]["per_task_type"] = {"qa": {"reviewed": 200}}
    result = decide(metrics, DecisionThresholds())
    assert result["decision"] == INSUFFICIENT
    assert "adversarial_pii" in result["checks"]["per_task_type_minimum"]["missing"]


def test_do_not_replace_on_disagreement_or_failure() -> None:
    metrics = base_metrics()
    metrics["pairs"]["disagreement_rate"] = 0.9
    assert decide(metrics, DecisionThresholds())["decision"] == DO_NOT_REPLACE

    metrics = base_metrics()
    metrics["candidate"]["failure_rate"] = 0.5
    assert decide(metrics, DecisionThresholds())["decision"] == DO_NOT_REPLACE


def test_zero_accepted_answers() -> None:
    metrics = base_metrics()
    metrics["candidate"]["cost_per_accepted_usd"] = None
    result = decide(metrics, DecisionThresholds())
    assert result["decision"] == DO_NOT_REPLACE
    assert any("zero accepted" in reason for reason in result["reasons"])

    metrics = base_metrics()
    metrics["production"]["cost_per_accepted_usd"] = None
    result = decide(metrics, DecisionThresholds())
    assert result["decision"] == INSUFFICIENT


def test_cost_and_latency_ratios_can_block_replacement() -> None:
    metrics = base_metrics()
    metrics["candidate"]["cost_per_accepted_usd"] = 0.95
    assert decide(metrics, DecisionThresholds())["decision"] == DO_NOT_REPLACE

    metrics = base_metrics()
    metrics["candidate"]["latency_ms"]["p95"] = 100.0
    assert decide(metrics, DecisionThresholds())["decision"] == DO_NOT_REPLACE


def test_threshold_hash_is_stable_and_sensitive() -> None:
    a = DecisionThresholds()
    b = DecisionThresholds()
    c = replace(a, max_disagreement_rate=0.5)
    assert a.sha256() == b.sha256()
    assert a.sha256() != c.sha256()

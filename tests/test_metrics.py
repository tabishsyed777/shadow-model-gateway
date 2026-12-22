from __future__ import annotations

import uuid

from shadowgw.metrics import (
    bootstrap_mean_ci,
    build_metrics,
    cost_per_accepted,
    disagreement_rate,
    p95,
    percentile_nearest_rank,
    slow_tail_mean,
)
from shadowgw.storage import Storage


def test_pure_formulas() -> None:
    values = list(range(1, 21))
    assert percentile_nearest_rank(values, 50) == 10
    assert p95(values) == 19  # ceil(0.95 * 20) = 19 -> 19th value
    assert p95([]) is None
    assert slow_tail_mean(values) == 20  # ceil(0.05 * 20) = 1 -> top value
    assert slow_tail_mean(list(range(1, 22))) == 20.5  # ceil(1.05) = 2 -> top two
    assert cost_per_accepted(10.0, 4) == 2.5
    assert cost_per_accepted(10.0, 0) is None
    assert disagreement_rate(3, 10) == 0.3
    assert disagreement_rate(0, 0) is None


def test_bootstrap_is_seeded_and_contains_mean() -> None:
    values = [1.0, 0.0, 1.0, 1.0, 0.0, 1.0, 0.0, 1.0]
    low, high = bootstrap_mean_ci(values, samples=500, seed=11)
    again = bootstrap_mean_ci(values, samples=500, seed=11)
    assert (low, high) == again
    mean = sum(values) / len(values)
    assert low <= mean <= high
    assert bootstrap_mean_ci([], samples=10) == (None, None)


def _insert_call(storage, **overrides):
    call = {
        "id": uuid.uuid4().hex,
        "request_id": "req",
        "run_id": "run",
        "role": "production",
        "model": "prod-large",
        "ts": "2026-12-22T10:00:00+00:00",
        "status": "ok",
        "latency_ms": 10.0,
        "timed_out": 0,
        "prompt_tokens": 100,
        "completion_tokens": 10,
        "cost_usd": 0.1,
        "attempts": 1,
        "price_table_version": "v1",
        "response_json": {"text": "hello", "tool_calls": []},
        "tool_proposals_json": None,
        "error": None,
    }
    call.update(overrides)
    storage.insert_call(call)
    return call


def _seed(storage: Storage, settings, *, both_unacceptable: bool = False) -> None:
    for index in (1, 2):
        storage.insert_request(
            request_id=f"req{index}",
            run_id="run",
            task_type="qa",
            request={"messages": [{"role": "user", "content": f"question {index}"}]},
            metadata={},
            sampling_decision="sampled",
            ts="2026-12-22T10:00:00+00:00",
        )
    prod1 = _insert_call(
        storage,
        id="prod1",
        request_id="req1",
        role="production",
        model=settings.production_model,
        latency_ms=10.0,
        cost_usd=1.0,
    )
    prod2 = _insert_call(
        storage,
        id="prod2",
        request_id="req2",
        role="production",
        model=settings.production_model,
        latency_ms=20.0,
        cost_usd=2.0,
    )
    cand1 = _insert_call(
        storage,
        id="cand1",
        request_id="req1",
        role="candidate",
        model=settings.candidate_model,
        latency_ms=5.0,
        cost_usd=0.5,
    )
    cand2 = _insert_call(
        storage,
        id="cand2",
        request_id="req2",
        role="candidate",
        model=settings.candidate_model,
        latency_ms=100.0,
        cost_usd=0.5,
        timed_out=1,
        status="timeout",
    )
    storage.create_pair(
        {
            "id": "pair1",
            "run_id": "run",
            "request_id": "req1",
            "production_call_id": prod1["id"],
            "candidate_call_id": cand1["id"],
            "a_call_id": prod1["id"],
            "b_call_id": cand1["id"],
            "task_type": "qa",
            "order_key": "0",
        }
    )
    storage.create_pair(
        {
            "id": "pair2",
            "run_id": "run",
            "request_id": "req2",
            "production_call_id": prod2["id"],
            "candidate_call_id": cand2["id"],
            "a_call_id": cand2["id"],
            "b_call_id": prod2["id"],
            "task_type": "qa",
            "order_key": "1",
        }
    )
    if both_unacceptable:
        a1, b1, a2, b2 = False, False, False, False
    else:
        a1, b1, a2, b2 = True, True, False, False
    storage.insert_review(
        {
            "id": "rev1",
            "pair_id": "pair1",
            "reviewer": "judge",
            "reviewer_kind": "judge",
            "a_acceptable": a1,
            "b_acceptable": b1,
            "same_or_different": "materially_different",
            "reason": "different",
        }
    )
    storage.insert_review(
        {
            "id": "rev2",
            "pair_id": "pair2",
            "reviewer": "judge",
            "reviewer_kind": "judge",
            "a_acceptable": a2,
            "b_acceptable": b2,
            "same_or_different": "same",
            "reason": "same",
        }
    )


def test_build_metrics_hand_computed(tmp_path, base_settings, price_table) -> None:
    storage = Storage(tmp_path / "metrics.db")
    storage.init()
    _seed(storage, base_settings)
    metrics = build_metrics(storage, base_settings, price_table, "run")

    production = metrics["production"]
    candidate = metrics["candidate"]
    assert production["calls"] == 2
    assert production["spend_usd"] == 3.0
    assert production["accepted_answers"] == 1
    assert production["cost_per_accepted_usd"] == 3.0
    assert production["latency_ms"]["p95"] == 20.0
    assert production["latency_ms"]["mean_slowest_5pct"] == 20.0

    assert candidate["calls"] == 2
    assert candidate["timeouts"] == 1
    assert candidate["spend_usd"] == 1.0
    assert candidate["accepted_answers"] == 1
    assert candidate["cost_per_accepted_usd"] == 1.0
    # Timeout is included and censored at its recorded latency.
    assert candidate["latency_ms"]["p95"] == 100.0
    assert candidate["latency_ms"]["mean_slowest_5pct"] == 100.0

    assert metrics["pairs"]["reviewed"] == 2
    assert metrics["pairs"]["disagreement_rate"] == 0.5
    assert metrics["paired_comparison"]["mean_acceptability_delta"] == 0.0
    assert metrics["paired_comparison"]["bootstrap_ci"]["low"] == 0.0
    assert metrics["paired_comparison"]["bootstrap_ci"]["high"] == 0.0
    # Two judged answers per review.
    assert metrics["review_costs"]["judge_usd"] == 0.008
    assert metrics["review_costs"]["reviewer_usd"] == 0.0


def test_zero_accepted_answers_is_undefined(tmp_path, base_settings, price_table) -> None:
    storage = Storage(tmp_path / "zero.db")
    storage.init()
    _seed(storage, base_settings, both_unacceptable=True)
    metrics = build_metrics(storage, base_settings, price_table, "run")
    for side in ("production", "candidate"):
        assert metrics[side]["accepted_answers"] == 0
        assert metrics[side]["cost_per_accepted_usd"] is None
        assert metrics[side]["cost_per_accepted_note"] == "undefined: zero accepted answers"


def test_task_type_filter(tmp_path, base_settings, price_table) -> None:
    storage = Storage(tmp_path / "filter.db")
    storage.init()
    _seed(storage, base_settings)
    qa = build_metrics(storage, base_settings, price_table, "run", task_type="qa")
    other = build_metrics(storage, base_settings, price_table, "run", task_type="tool_use")
    assert qa["pairs"]["reviewed"] == 2
    assert other["pairs"]["reviewed"] == 0
    assert other["pairs"]["per_task_type"] == {}

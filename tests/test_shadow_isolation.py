from __future__ import annotations

import statistics
import time
from dataclasses import replace

from shadowgw.providers import FakeProvider

ADDED_LATENCY_BUDGET_MS = 100


def _body(index: int, task_type: str = "qa") -> dict:
    return {
        "messages": [{"role": "user", "content": f"isolation check {index}"}],
        "task_type": task_type,
    }


def _expected_raw(settings, body: dict) -> dict:
    payload = {k: v for k, v in body.items() if k not in {"task_type", "run_id", "metadata"}}
    result = FakeProvider({}).complete(payload, settings.production_model, 1.0, body["task_type"])
    return result.raw


def _median_latency(client, body_factory, count: int = 6) -> float:
    samples = []
    for index in range(count):
        started = time.perf_counter()
        response = client.post("/v1/chat/completions", json=body_factory(index))
        samples.append(time.perf_counter() - started)
        assert response.status_code == 200
    return statistics.median(samples)


def test_candidate_hang_does_not_change_production(harness_factory, base_settings) -> None:
    baseline = harness_factory(
        settings=replace(base_settings, database=str(base_settings.database_path.parent / "baseline.db"), shadow=replace(base_settings.shadow, enabled=False))
    )
    hanging_settings = replace(
        base_settings,
        database=str(base_settings.database_path.parent / "hanging.db"),
        shadow=replace(base_settings.shadow, timeout_ms=100, enabled=True),
    )
    hanging = harness_factory(
        candidate=FakeProvider({"hang_ms": 500}),
        settings=hanging_settings,
    )

    with baseline.client() as client:
        baseline_latency = _median_latency(client, _body)
    with hanging.client() as client:
        hanging_latency = _median_latency(client, _body)
        for index in range(6):
            response = client.post("/v1/chat/completions", json=_body(100 + index))
            assert response.status_code == 200
            assert response.json() == _expected_raw(base_settings, _body(100 + index))
        hanging.shadow.wait_idle()
        assert hanging.storage.list_calls(role="candidate")
    added_ms = (hanging_latency - baseline_latency) * 1000
    assert added_ms < ADDED_LATENCY_BUDGET_MS, f"added {added_ms:.1f}ms exceeds budget"
    assert hanging.storage.list_calls(role="candidate")[0]["status"] == "timeout"


def test_candidate_down_and_malformed(harness_factory, base_settings) -> None:
    for behavior, expected_status in (
        ({"down": True}, "failed"),
        ({"malformed": True}, "malformed"),
    ):
        harness = harness_factory(
            candidate=FakeProvider(behavior),
            settings=replace(
                base_settings,
                database=str(base_settings.database_path.parent / f"{expected_status}.db"),
                shadow=replace(base_settings.shadow, max_retries=1, retry_backoff_ms=1),
            ),
        )
        body = _body(7)
        with harness.client() as client:
            response = client.post("/v1/chat/completions", json=body)
            assert response.status_code == 200
            assert response.json() == _expected_raw(base_settings, body)
            harness.shadow.wait_idle()
        calls = harness.storage.list_calls(role="candidate")
        assert len(calls) == 1
        assert calls[0]["status"] == expected_status
        assert harness.storage.list_pairs() == []


def test_kill_switch_and_budget_and_sampling(harness_factory, base_settings) -> None:
    # Kill switch
    harness = harness_factory()
    harness.storage.set_setting("shadow_enabled", False)
    with harness.client() as client:
        client.post("/v1/chat/completions", json=_body(1))
        harness.shadow.wait_idle()
    assert harness.storage.list_calls(role="candidate") == []
    audit = [row["kind"] for row in harness.storage.list_audit()]
    assert "shadow_skipped" in audit

    # Budget cap
    budget_settings = replace(
        base_settings,
        database=str(base_settings.database_path.parent / "budget.db"),
        budget=replace(base_settings.budget, daily_usd=0.0),
    )
    harness = harness_factory(settings=budget_settings)
    with harness.client() as client:
        client.post("/v1/chat/completions", json=_body(2))
        harness.shadow.wait_idle()
    assert harness.storage.list_calls(role="candidate") == []
    assert any(
        row["kind"] == "shadow_skipped" and "daily_budget" in row["detail_json"]
        for row in harness.storage.list_audit()
    )

    # Sampling rate zero
    sampling_settings = replace(
        base_settings,
        database=str(base_settings.database_path.parent / "sampling.db"),
        sampling=replace(base_settings.sampling, rate=0.0),
    )
    harness = harness_factory(settings=sampling_settings)
    with harness.client() as client:
        client.post("/v1/chat/completions", json=_body(3))
        harness.shadow.wait_idle()
    assert harness.storage.list_calls(role="candidate") == []
    request = harness.storage.list_requests("live")[0]
    assert request["sampling_decision"] == "skipped:rate"

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

from shadowgw.sampling import decide_sampling, deterministic_fraction
from shadowgw.settings import SamplingSettings
from shadowgw.storage import Storage


def make_storage(tmp_path, settings):
    storage = Storage(tmp_path / "sampling.db")
    storage.init()
    return storage


def test_deterministic_fraction() -> None:
    assert deterministic_fraction(7, "abc") == deterministic_fraction(7, "abc")
    assert deterministic_fraction(7, "abc") != deterministic_fraction(8, "abc")
    assert 0 <= deterministic_fraction(7, "abc") < 1


def test_rate_and_task_filters(tmp_path) -> None:
    storage = make_storage(tmp_path, None)
    settings = SamplingSettings(rate=1.0, seed=7, max_per_hour=100)
    assert decide_sampling(settings, storage, request_id="r1", task_type="qa").sampled
    assert not decide_sampling(
        replace(settings, rate=0.0), storage, request_id="r1", task_type="qa"
    ).sampled
    assert not decide_sampling(
        replace(settings, exclude_task_types=("qa",)), storage, request_id="r1", task_type="qa"
    ).sampled
    assert not decide_sampling(
        replace(settings, include_task_types=("tool_use",)),
        storage,
        request_id="r1",
        task_type="qa",
    ).sampled
    assert decide_sampling(
        replace(settings, include_task_types=("qa",)),
        storage,
        request_id="r1",
        task_type="qa",
    ).sampled


def test_hourly_cap(tmp_path) -> None:
    storage = make_storage(tmp_path, None)
    now = datetime.now(timezone.utc)
    storage.insert_request(
        request_id="old",
        run_id="live",
        task_type="qa",
        request={"messages": []},
        metadata={},
        sampling_decision="sampled",
        ts=(now - timedelta(hours=2)).isoformat(),
    )
    storage.insert_request(
        request_id="recent",
        run_id="live",
        task_type="qa",
        request={"messages": []},
        metadata={},
        sampling_decision="sampled",
        ts=(now - timedelta(minutes=5)).isoformat(),
    )
    settings = SamplingSettings(rate=1.0, seed=7, max_per_hour=1)
    decision = decide_sampling(settings, storage, request_id="new", task_type="qa", now=now)
    assert not decision.sampled
    assert decision.reason == "hourly_cap"

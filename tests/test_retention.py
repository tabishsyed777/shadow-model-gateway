from __future__ import annotations

from datetime import datetime, timedelta, timezone

from shadowgw.storage import Storage


def _seed(storage: Storage, ts: str, suffix: str) -> None:
    storage.insert_request(
        request_id=f"req{suffix}",
        run_id="run",
        task_type="qa",
        request={"messages": []},
        metadata={},
        sampling_decision="sampled",
        ts=ts,
    )
    storage.insert_call(
        {
            "id": f"prod{suffix}",
            "request_id": f"req{suffix}",
            "run_id": "run",
            "role": "production",
            "model": "prod-large",
            "ts": ts,
            "status": "ok",
            "latency_ms": 1.0,
            "response_json": {"text": "hi"},
        }
    )
    storage.insert_call(
        {
            "id": f"cand{suffix}",
            "request_id": f"req{suffix}",
            "run_id": "run",
            "role": "candidate",
            "model": "cand-small",
            "ts": ts,
            "status": "ok",
            "latency_ms": 1.0,
            "response_json": {"text": "hi"},
        }
    )
    storage.create_pair(
        {
            "id": f"pair{suffix}",
            "run_id": "run",
            "request_id": f"req{suffix}",
            "production_call_id": f"prod{suffix}",
            "candidate_call_id": f"cand{suffix}",
            "a_call_id": f"prod{suffix}",
            "b_call_id": f"cand{suffix}",
            "task_type": "qa",
            "created_at": ts,
            "order_key": "0",
        }
    )
    storage.insert_review(
        {
            "id": f"rev{suffix}",
            "pair_id": f"pair{suffix}",
            "reviewer": "alice",
            "a_acceptable": True,
            "b_acceptable": True,
            "same_or_different": "same",
            "reason": "same",
            "created_at": ts,
        }
    )


def test_retention_purges_old_rows_and_keeps_recent(tmp_path) -> None:
    storage = Storage(tmp_path / "retention.db")
    storage.init()
    now = datetime.now(timezone.utc)
    old = (now - timedelta(days=60)).isoformat()
    recent = (now - timedelta(days=1)).isoformat()
    _seed(storage, old, "old")
    _seed(storage, recent, "new")
    cutoff = (now - timedelta(days=30)).isoformat()
    counts = storage.purge_before(cutoff)
    assert counts == {"reviews": 1, "pairs": 1, "calls": 2, "requests": 1}
    assert storage.get_request("reqold") is None
    assert storage.get_pair("pairold") is None
    assert storage.review_for_pair("pairold") is None
    assert storage.get_request("reqnew") is not None
    assert storage.get_pair("pairnew") is not None
    assert storage.review_for_pair("pairnew") is not None

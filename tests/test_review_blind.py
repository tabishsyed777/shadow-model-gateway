from __future__ import annotations

import json

from shadowgw.providers import ProviderResult


class ModelNamingProvider:
    kind = "fake"

    def __init__(self, model_name: str):
        self.model_name = model_name

    def complete(self, request, model, timeout_s, task_type="general"):
        return ProviderResult(
            text=f"I am {self.model_name}, happy to help.",
            tool_calls=[
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "lookup",
                        "arguments": json.dumps({"model_hint": self.model_name}),
                    },
                }
            ],
            prompt_tokens=3,
            completion_tokens=2,
            model=model,
            raw={"choices": [{"message": {"content": f"I am {self.model_name}"}}]},
        )


def _post(client, index: int, task_type: str = "qa"):
    response = client.post(
        "/v1/chat/completions",
        json={
            "messages": [{"role": "user", "content": f"hello {index}"}],
            "task_type": task_type,
        },
    )
    assert response.status_code == 200, response.text
    return response


def test_blind_api_hides_identity_everywhere(harness_factory) -> None:
    harness = harness_factory(
        production=ModelNamingProvider("prod large"),
        candidate=ModelNamingProvider("cand-small"),
    )
    with harness.client() as client:
        _post(client, 1)
        harness.shadow.wait_idle()
        pair_row = harness.storage.list_pairs()[0]
        body = client.get("/api/review/next").json()["pair"]

    dumped = json.dumps(body)
    assert set(body) == {"pair_id", "task_type", "prompt", "a", "b", "judgement_options"}
    assert set(body["a"]) == {"response", "tool_calls"}
    assert set(body["b"]) == {"response", "tool_calls"}
    for forbidden in (
        "prod-large",
        "cand-small",
        "production",
        "candidate",
        pair_row["production_call_id"],
        pair_row["candidate_call_id"],
        "cost",
        "latency",
        "tokens",
    ):
        assert forbidden not in dumped
    # No metadata keys that could carry identity.
    metadata_keys = {"model", "cost", "latency", "latency_ms", "prompt_tokens", "completion_tokens"}

    def walk(value):
        if isinstance(value, dict):
            assert not (set(value) & metadata_keys)
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(body)
    assert "[model]" in dumped
    arguments = json.loads(body["a"]["tool_calls"][0]["function"]["arguments"])
    assert arguments["model_hint"] == "[model]"


def test_ab_order_is_randomised_and_balanced(harness_factory) -> None:
    harness = harness_factory()
    with harness.client() as client:
        for index in range(30):
            _post(client, index)
        harness.shadow.wait_idle()
    pairs = harness.storage.list_pairs()
    assert len(pairs) == 30
    a_is_production = sum(1 for pair in pairs if pair["a_call_id"] == pair["production_call_id"])
    assert 0 < a_is_production < len(pairs)
    for pair in pairs:
        assert {pair["a_call_id"], pair["b_call_id"]} == {
            pair["production_call_id"],
            pair["candidate_call_id"],
        }


def test_review_validation_and_duplicate(harness_factory) -> None:
    harness = harness_factory()
    with harness.client() as client:
        _post(client, 1)
        harness.shadow.wait_idle()
        pair = harness.storage.list_pairs()[0]
        url = f"/api/review/{pair['id']}"
        payload = {
            "reviewer": "alice",
            "a_acceptable": True,
            "b_acceptable": False,
            "same_or_different": "materially_different",
            "reason": "A is more complete.",
        }
        assert client.post(url, json={**payload, "reason": ""}).status_code == 400
        assert client.post(url, json={**payload, "same_or_different": "maybe"}).status_code == 400
        assert client.post(url, json=payload).status_code == 200
        assert client.post(url, json=payload).status_code == 400
        assert client.get("/api/review/next").json()["pair"] is None

from __future__ import annotations

import json

from shadowgw.providers import FakeProvider, ProviderResult, RecordingProvider
from shadowgw.redaction import RedactionError, Redactor


class EchoProvider:
    kind = "fake"

    def complete(self, request, model, timeout_s, task_type="general"):
        text = json.dumps(request, sort_keys=True)
        return ProviderResult(
            text=text,
            tool_calls=[],
            prompt_tokens=10,
            completion_tokens=10,
            model=model,
            raw={"choices": [{"message": {"content": text}}]},
        )


class FailingRedactor(Redactor):
    def redact_value(self, value, _depth=0):
        raise RedactionError("forced redaction failure")

    def redact_text(self, text):
        raise RedactionError("forced redaction failure")


CANARIES = [
    "canary1@example.com",
    "+1-555-9999",
    "321-54-9876",
    "4111 1111 1111 1111",
    "sk-live-CANARY123456",
    "ACME-CANARY1234",
]


def _payload() -> dict:
    return {
        "messages": [
            {"role": "user", "content": f"contact {CANARIES[0]} or {CANARIES[1]}"},
            {
                "role": "tool",
                "tool_call_id": "t1",
                "content": json.dumps(
                    {
                        "nested": {
                            "ssn": CANARIES[2],
                            "card": CANARIES[3],
                            "headers": {"authorization": f"Bearer {CANARIES[4]}"},
                            "ticket": CANARIES[5],
                        }
                    }
                ),
            },
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "lookup",
                    "parameters": {
                        "type": "object",
                        "properties": {"note": {"default": CANARIES[0]}},
                    },
                },
            }
        ],
        "task_type": "adversarial_pii",
    }


def test_planted_secrets_never_reach_candidate_database_or_logs(
    harness_factory, caplog
) -> None:
    caplog.set_level("DEBUG")
    candidate = RecordingProvider(FakeProvider({}))
    harness = harness_factory(production=EchoProvider(), candidate=candidate)
    with harness.client() as client:
        response = client.post("/v1/chat/completions", json=_payload())
        assert response.status_code == 200
        harness.shadow.wait_idle()

    # The production caller still gets the production response unchanged.
    assert CANARIES[0] in json.dumps(response.json())
    assert CANARIES[2] in json.dumps(response.json())

    candidate_text = json.dumps(candidate.requests, sort_keys=True)
    database_text = harness.storage.dump_text()
    log_text = caplog.text
    for canary in CANARIES:
        assert canary not in candidate_text, f"candidate saw {canary}"
        assert canary not in database_text, f"database stored {canary}"
        assert canary not in log_text, f"logs contained {canary}"


def test_redaction_failure_does_not_mirror(harness_factory) -> None:
    candidate = RecordingProvider(FakeProvider({}))
    harness = harness_factory(candidate=candidate, redactor=FailingRedactor())
    with harness.client() as client:
        response = client.post("/v1/chat/completions", json=_payload())
        assert response.status_code == 200
        harness.shadow.wait_idle()

    assert candidate.requests == []
    calls = harness.storage.list_calls(role="candidate")
    assert len(calls) == 1
    assert calls[0]["status"] == "redaction_failed"
    assert calls[0]["response_json"] is None
    assert any(row["kind"] == "redaction_failed" for row in harness.storage.list_audit())

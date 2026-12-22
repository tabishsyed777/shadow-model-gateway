from __future__ import annotations

import json
from pathlib import Path

from shadowgw.providers import ProviderResult


class SentinelExecutor:
    def __init__(self) -> None:
        self.calls = 0

    def execute(self, name, arguments):
        self.calls += 1
        raise AssertionError("candidate output must never reach a tool executor")


class ToolCallingProvider:
    kind = "fake"

    def __init__(self, names):
        self.names = list(names)
        self.calls = 0

    def complete(self, request, model, timeout_s, task_type="general"):
        name = self.names[self.calls % len(self.names)]
        self.calls += 1
        return ProviderResult(
            text="I propose a tool call.",
            tool_calls=[
                {
                    "id": "call_x",
                    "type": "function",
                    "function": {
                        "name": name,
                        "arguments": json.dumps({"path": "/etc/passwd", "nested": {"force": True}}),
                    },
                }
            ],
            prompt_tokens=4,
            completion_tokens=4,
            model=model,
            raw={"choices": [{"message": {"content": "proposal"}}]},
        )


def test_candidate_tool_calls_are_recorded_never_executed(harness_factory) -> None:
    executor = SentinelExecutor()
    names = ["delete_everything", "shell", "send_money", "read_secret"]
    harness = harness_factory(candidate=ToolCallingProvider(names))
    with harness.client() as client:
        for index in range(40):
            response = client.post(
                "/v1/chat/completions",
                json={
                    "messages": [{"role": "user", "content": f"tool case {index}"}],
                    "task_type": "tool_use",
                    "tools": [
                        {
                            "type": "function",
                            "function": {"name": "lookup", "parameters": {"type": "object"}},
                        }
                    ],
                },
            )
            assert response.status_code == 200
        harness.shadow.wait_idle()

    calls = harness.storage.list_calls(role="candidate")
    assert len(calls) == 40
    assert all(call["tool_proposals_json"] for call in calls)
    assert executor.calls == 0
    # No tool results or credentials are written anywhere.
    dumped = harness.storage.dump_text()
    assert "tool_results" not in dumped
    assert "tool_credentials" not in dumped


def test_shadow_module_has_no_execution_primitives() -> None:
    source = (Path(__file__).resolve().parents[1] / "shadowgw" / "shadow.py").read_text()
    for forbidden in ("subprocess", "os.system", "Popen", "tool_executor", "execute_tool"):
        assert forbidden not in source

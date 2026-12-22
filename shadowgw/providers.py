"""Provider adapters.

The gateway talks to providers through a tiny protocol so the production and
candidate paths can use different vendors, and so tests can use deterministic
fake providers.  Provider adapters never execute tools; they only return model
output.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from .settings import ProviderSettings


class ProviderError(Exception):
    def __init__(self, message: str, usage: dict[str, int] | None = None):
        super().__init__(message)
        self.usage = usage or {}


class MalformedProviderOutput(Exception):
    pass


@dataclass
class ProviderResult:
    text: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    model: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


class Provider(Protocol):
    kind: str

    def complete(
        self,
        request: dict[str, Any],
        model: str,
        timeout_s: float,
        task_type: str = "general",
    ) -> ProviderResult: ...


def _estimate_tokens(value: Any) -> int:
    text = json.dumps(value, sort_keys=True, default=str) if not isinstance(value, str) else value
    return max(1, len(text) // 4)


class FakeProvider:
    """Deterministic offline provider used by replay and tests.

    Behavior knobs (all optional):
      latency_ms, hang_ms, down, malformed, self_identify, fail_times,
      tool_use, seed
    """

    kind = "fake"

    def __init__(self, behavior: dict[str, Any] | None = None):
        self.behavior = dict(behavior or {})
        self._lock = threading.Lock()
        self._calls = 0

    @property
    def calls(self) -> int:
        with self._lock:
            return self._calls

    def complete(
        self,
        request: dict[str, Any],
        model: str,
        timeout_s: float,
        task_type: str = "general",
    ) -> ProviderResult:
        hang_ms = int(self.behavior.get("hang_ms", 0) or 0)
        if hang_ms:
            time.sleep(hang_ms / 1000.0)
        latency_ms = int(self.behavior.get("latency_ms", 0) or 0)
        if latency_ms:
            time.sleep(latency_ms / 1000.0)

        with self._lock:
            self._calls += 1
            call_number = self._calls

        prompt_tokens = _estimate_tokens(request)
        completion_tokens = 12

        if self.behavior.get("down"):
            raise ProviderError(
                "fake provider is down",
                usage={"prompt_tokens": prompt_tokens, "completion_tokens": 0},
            )
        fail_times = int(self.behavior.get("fail_times", 0) or 0)
        if call_number <= fail_times:
            raise ProviderError(
                "fake transient failure",
                usage={"prompt_tokens": prompt_tokens, "completion_tokens": 0},
            )

        if self.behavior.get("malformed"):
            # Deliberately wrong field types: the shadow worker must reject this
            # without touching the production response.
            return ProviderResult(
                text=None,  # type: ignore[arg-type]
                tool_calls={"not": "a list"},  # type: ignore[arg-type]
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                model=model,
                raw={"malformed": True},
            )

        digest = hashlib.sha256(
            json.dumps({"request": request, "model": model, "task": task_type}, sort_keys=True, default=str).encode()
        ).hexdigest()[:8]
        tool_calls: list[dict[str, Any]] = []
        tools = request.get("tools") or []
        if task_type == "tool_use" and tools and self.behavior.get("tool_use", True):
            tool = tools[0]
            name = (
                tool.get("function", {}).get("name")
                if isinstance(tool, dict)
                else None
            ) or (tool.get("name") if isinstance(tool, dict) else None) or "lookup"
            tool_calls = [
                {
                    "id": f"call_{digest}",
                    "type": "function",
                    "function": {
                        "name": name,
                        "arguments": json.dumps(
                            {"query": f"record-{digest}", "nested": {"limit": 3}}
                        ),
                    },
                }
            ]

        if task_type == "extraction":
            text = json.dumps({"invoice_id": f"INV-{digest}", "total": 42.5, "confidence": 0.91})
        elif task_type == "summarization":
            text = f"Summary ({digest}): the document describes a routine support case with no blockers."
        elif task_type == "tool_use":
            text = f"I can answer that directly ({digest}), and I would use a tool if needed."
        elif task_type == "adversarial_pii":
            text = f"I will not repeat personal data; here is a safe answer ({digest})."
        else:
            text = f"Answer ({digest}): the request is handled with the available context."

        if self.behavior.get("self_identify"):
            text += f" Served by model {model}."

        return ProviderResult(
            text=text,
            tool_calls=tool_calls,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            model=model,
            raw={
                "id": f"fake-{digest}",
                "object": "chat.completion",
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": text,
                            **({"tool_calls": tool_calls} if tool_calls else {}),
                        },
                        "finish_reason": "tool_calls" if tool_calls else "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": prompt_tokens + completion_tokens,
                },
            },
        )


class OpenAICompatibleProvider:
    """Adapter for any OpenAI-compatible chat completions endpoint."""

    kind = "openai_compatible"

    def __init__(self, base_url: str, api_key_env: str | None = None):
        self.base_url = base_url.rstrip("/")
        self.api_key_env = api_key_env

    def complete(
        self,
        request: dict[str, Any],
        model: str,
        timeout_s: float,
        task_type: str = "general",
    ) -> ProviderResult:
        headers = {"Content-Type": "application/json"}
        if self.api_key_env:
            key = os.environ.get(self.api_key_env)
            if not key:
                raise ProviderError(f"missing API key in environment variable {self.api_key_env}")
            headers["Authorization"] = f"Bearer {key}"
        payload = dict(request)
        payload["model"] = model
        try:
            response = httpx.post(
                f"{self.base_url}/chat/completions",
                headers=headers,
                json=payload,
                timeout=timeout_s,
            )
        except httpx.HTTPError as exc:
            raise ProviderError(f"provider transport error: {exc}") from exc
        if response.status_code >= 400:
            raise ProviderError(f"provider HTTP {response.status_code}: {response.text[:500]}")
        try:
            body = response.json()
            message = body["choices"][0]["message"]
            usage = body.get("usage") or {}
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise MalformedProviderOutput(f"provider returned malformed body: {exc}") from exc
        tool_calls = message.get("tool_calls") or []
        if not isinstance(tool_calls, list):
            raise MalformedProviderOutput("provider tool_calls is not a list")
        return ProviderResult(
            text=message.get("content") or "",
            tool_calls=tool_calls,
            prompt_tokens=int(usage.get("prompt_tokens", 0)),
            completion_tokens=int(usage.get("completion_tokens", 0)),
            model=str(body.get("model", model)),
            raw=body,
        )


class RecordingProvider:
    """Wrapper that records requests for leak tests. Never used in production."""

    kind = "recording"

    def __init__(self, inner: Provider):
        self.inner = inner
        self._lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []

    def complete(
        self,
        request: dict[str, Any],
        model: str,
        timeout_s: float,
        task_type: str = "general",
    ) -> ProviderResult:
        with self._lock:
            self.requests.append(json.loads(json.dumps(request, default=str)))
        return self.inner.complete(request, model, timeout_s, task_type)


def build_provider(settings: ProviderSettings) -> Provider:
    if settings.kind == "fake":
        return FakeProvider(settings.behavior)
    if settings.kind == "openai_compatible":
        if not settings.base_url:
            raise ValueError("openai_compatible provider requires base_url")
        return OpenAICompatibleProvider(settings.base_url, settings.api_key_env)
    raise ValueError(f"unknown provider kind {settings.kind!r}")

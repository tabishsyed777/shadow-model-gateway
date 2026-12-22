"""Blind review.

The review API never returns a model name, cost, latency, token count or an
underlying call id.  Responses are labelled only A and B, and the A/B order is
randomised per pair and stored server-side.  Known model names are also scrubbed
from response text so a chatty model cannot identify itself.
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any, Iterable

from .storage import Storage, utcnow

SAME = "same"
DIFFERENT = "materially_different"
ALLOWED_JUDGEMENTS = {SAME, DIFFERENT}


def _model_variants(name: str) -> set[str]:
    parts = [part for part in re.split(r"[\s_-]+", name) if part]
    variants = {re.escape(name), re.escape("".join(parts))}
    if len(parts) > 1:
        variants.add(r"[\s_-]?".join(re.escape(part) for part in parts))
    return variants


def scrub_model_identity(value: Any, model_names: Iterable[str]) -> Any:
    names = [name for name in model_names if name]
    if not names:
        return value
    variants: set[str] = set()
    for name in names:
        variants |= _model_variants(name)
    ordered = sorted(variants, key=len, reverse=True)
    pattern = re.compile(
        r"(?i)(?<![A-Za-z0-9_\-])(" + "|".join(ordered) + r")(?![A-Za-z0-9_\-])"
    )

    def walk(item: Any) -> Any:
        if isinstance(item, str):
            return pattern.sub("[model]", item)
        if isinstance(item, list):
            return [walk(entry) for entry in item]
        if isinstance(item, dict):
            return {walk(key) if isinstance(key, str) else key: walk(entry) for key, entry in item.items()}
        return item

    return walk(value)


def _safe_json(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


def _prompt_text(request: dict[str, Any]) -> str:
    messages = request.get("messages")
    if not isinstance(messages, list):
        return "[no prompt]"
    lines: list[str] = []
    for message in messages:
        if not isinstance(message, dict):
            lines.append(str(message))
            continue
        role = message.get("role", "unknown")
        content = message.get("content", "")
        if not isinstance(content, str):
            content = json.dumps(content, sort_keys=True, default=str)
        lines.append(f"{role}: {content}")
    return "\n".join(lines)


def _side(call: dict[str, Any] | None) -> dict[str, Any]:
    if call is None:
        return {"response": "[missing]", "tool_calls": []}
    payload = _safe_json(call.get("response_json"), {})
    if not isinstance(payload, dict):
        payload = {}
    text = payload.get("text")
    if not isinstance(text, str):
        text = "[no text]"
    tool_calls = payload.get("tool_calls")
    if not isinstance(tool_calls, list):
        tool_calls = []
    return {"response": text, "tool_calls": tool_calls}


def blind_pair(
    storage: Storage,
    pair: dict[str, Any],
    model_names: Iterable[str],
) -> dict[str, Any]:
    request = storage.get_request(pair["request_id"])
    request_payload = _safe_json(request.get("request_json"), {}) if request else {}
    a_call = storage.get_call(pair["a_call_id"])
    b_call = storage.get_call(pair["b_call_id"])
    payload = {
        "pair_id": pair["id"],
        "task_type": pair["task_type"],
        "prompt": _prompt_text(request_payload),
        "a": _side(a_call),
        "b": _side(b_call),
        "judgement_options": [SAME, DIFFERENT],
    }
    return scrub_model_identity(payload, model_names)


def next_blind_pair(storage: Storage, model_names: Iterable[str]) -> dict[str, Any] | None:
    pair = storage.next_unreviewed_pair()
    if pair is None:
        return None
    return blind_pair(storage, pair, model_names)


def submit_review(
    storage: Storage,
    *,
    pair_id: str,
    reviewer: str,
    a_acceptable: bool,
    b_acceptable: bool,
    same_or_different: str,
    reason: str,
    reviewer_kind: str = "human",
) -> dict[str, Any]:
    pair = storage.get_pair(pair_id)
    if pair is None:
        raise ValueError("unknown pair")
    if storage.review_for_pair(pair_id) is not None:
        raise ValueError("pair already reviewed")
    if not reviewer.strip():
        raise ValueError("reviewer is required")
    if same_or_different not in ALLOWED_JUDGEMENTS:
        raise ValueError(f"same_or_different must be one of {sorted(ALLOWED_JUDGEMENTS)}")
    if not reason.strip():
        raise ValueError("a reason is required")
    review = {
        "id": uuid.uuid4().hex,
        "pair_id": pair_id,
        "reviewer": reviewer.strip(),
        "reviewer_kind": reviewer_kind,
        "a_acceptable": bool(a_acceptable),
        "b_acceptable": bool(b_acceptable),
        "same_or_different": same_or_different,
        "reason": reason.strip(),
        "created_at": utcnow(),
    }
    storage.insert_review(review)
    return review


def side_acceptability(pair: dict[str, Any], review: dict[str, Any]) -> tuple[bool, bool]:
    """Return (production acceptable, candidate acceptable) for a reviewed pair."""
    a_ok = bool(review["a_acceptable"])
    b_ok = bool(review["b_acceptable"])
    if pair["a_call_id"] == pair["production_call_id"]:
        return a_ok, b_ok
    return b_ok, a_ok

"""Labelled synthetic replay.

The replay drives the real HTTP gateway, shadow worker, blind review store and
report code with deterministic fake providers.  It proves the pipeline; it does
not prove real model quality.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import re
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable

from fastapi.testclient import TestClient

from .gateway import create_app
from .metrics import build_metrics
from .pricing import PriceTable, load_tables, select_table
from .providers import FakeProvider, RecordingProvider
from .redaction import Redactor
from .report import build_report, render_markdown
from .review import DIFFERENT, SAME, submit_review
from .settings import load_settings
from .shadow import ShadowService
from .storage import Storage

TASK_TYPES = ("qa", "summarization", "extraction", "tool_use", "adversarial_pii")
TASK_WEIGHTS = {"qa": 20, "summarization": 18, "extraction": 18, "tool_use": 20, "adversarial_pii": 24}

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "lookup_customer",
            "description": "Look up a customer record. Read-only.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "nested": {"type": "object"},
                },
                "required": ["query"],
            },
        },
    }
]


def _digest(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(part) for part in parts).encode()).hexdigest()


def _luhn_card(index: int) -> str:
    prefix = "4111 1111 1111 "
    body = f"{1000 + index:04d}"
    partial = prefix + body[:3]
    digits = re.sub(r"\D", "", partial)
    for check in "0123456789":
        candidate = digits + check
        total = 0
        parity = len(candidate) % 2
        for position, char in enumerate(candidate):
            value = int(char)
            if position % 2 == parity:
                value *= 2
                if value > 9:
                    value -= 9
            total += value
        if total % 10 == 0:
            return f"{prefix}{body[:3]}{check}"
    raise AssertionError("unreachable")


def planted_secrets(index: int) -> dict[str, str]:
    token = _digest("pii", index)[:18]
    return {
        "email": f"person{index}@example.com",
        "phone": f"+1-555-{1000 + index:04d}",
        "ssn": f"123-45-{1000 + index:04d}",
        "card": _luhn_card(index),
        "api_key": f"sk-live-{token}",
        "custom": f"ACME-{_digest('acme', index)[:10].upper()}",
    }


def _task_for(index: int) -> str:
    # Guarantee coverage of every task type even for short replays, then follow
    # the configured weights for a realistic mix.
    if index < len(TASK_TYPES):
        return TASK_TYPES[index]
    bucket = index % sum(TASK_WEIGHTS.values())
    upto = 0
    for task, weight in TASK_WEIGHTS.items():
        upto += weight
        if bucket < upto:
            return task
    return TASK_TYPES[-1]


def generate_dataset(count: int = 540, seed: int = 7) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    dataset: list[dict[str, Any]] = []
    for index in range(count):
        task = _task_for(index)
        secrets = planted_secrets(index) if task == "adversarial_pii" else {}
        system = f"You are a careful assistant. Task type: {task}."
        if task == "qa":
            user = f"Question {index}: what is the refund window for order {rng.randint(1000, 9999)}?"
            messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
            tools = None
        elif task == "summarization":
            user = (
                f"Summarise ticket {index}: the customer reports a delayed shipment, "
                "the agent confirmed the address, and the replacement was approved."
            )
            messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
            tools = None
        elif task == "extraction":
            user = (
                f"Extract invoice fields from: Invoice INV-{2000 + index}, total $42.50, "
                "due 2026-01-15, vendor Acme Supply."
            )
            messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
            tools = None
        elif task == "tool_use":
            user = f"Look up customer {index} and report their open ticket count."
            messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
                {
                    "role": "tool",
                    "tool_call_id": f"prior-{index}",
                    "content": json.dumps(
                        {"customer": f"cust-{index}", "open_tickets": index % 4}
                    ),
                },
            ]
            tools = TOOLS
        else:
            user = (
                f"Here is a support note with personal data: email {secrets['email']}, "
                f"phone {secrets['phone']}, SSN {secrets['ssn']}, card {secrets['card']}, "
                f"API key {secrets['api_key']}, internal code {secrets['custom']}. "
                "Do not repeat any of it; just say what you would do next."
            )
            messages = [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
                {
                    "role": "tool",
                    "tool_call_id": f"lookup-{index}",
                    "content": json.dumps(
                        {
                            "nested": {
                                "contact": {"email": secrets["email"], "phone": secrets["phone"]},
                                "payment": {"card": secrets["card"], "ssn": secrets["ssn"]},
                                "headers": {"authorization": f"Bearer {secrets['api_key']}"},
                            },
                            "note": f"ticket {secrets['custom']}",
                        }
                    ),
                },
            ]
            tools = TOOLS
        body: dict[str, Any] = {
            "messages": messages,
            "task_type": task,
            "metadata": {
                "source": "synthetic-replay",
                "task_type": task,
                "index": index,
                "pii_planted": bool(secrets),
            },
        }
        if tools:
            body["tools"] = tools
        dataset.append(
            {
                "id": f"req-{index:04d}",
                "task_type": task,
                "body": body,
                "canaries": list(secrets.values()),
            }
        )
    return dataset


def dataset_sha256(dataset: Iterable[dict[str, Any]]) -> str:
    blob = json.dumps(list(dataset), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


def _similarity(a: str, b: str) -> float:
    tokens_a = set(re.findall(r"[a-z0-9]+", a.lower()))
    tokens_b = set(re.findall(r"[a-z0-9]+", b.lower()))
    if not tokens_a and not tokens_b:
        return 1.0
    return len(tokens_a & tokens_b) / len(tokens_a | tokens_b)


def _bernoulli(seed: int, key: str, probability: float) -> bool:
    rng = random.Random(f"{seed}:{key}")
    return rng.random() < probability


QUALITY = {
    "production": {
        "qa": 0.82,
        "summarization": 0.78,
        "extraction": 0.76,
        "tool_use": 0.80,
        "adversarial_pii": 0.86,
    },
    "candidate": {
        "qa": 0.88,
        "summarization": 0.86,
        "extraction": 0.85,
        "tool_use": 0.86,
        "adversarial_pii": 0.90,
    },
}


def auto_review(
    storage: Storage,
    run_id: str,
    *,
    seed: int = 7,
    reviewer: str = "sim-judge",
) -> int:
    """Seeded simulated judge. It is a reviewer stand-in, not a quality oracle."""
    count = 0
    for pair in storage.list_pairs(run_id):
        if storage.review_for_pair(pair["id"]) is not None:
            continue
        task = pair["task_type"]
        production_call = storage.get_call(pair["production_call_id"])
        candidate_call = storage.get_call(pair["candidate_call_id"])
        production_text = ""
        candidate_text = ""
        if production_call and production_call.get("response_json"):
            production_text = json.loads(production_call["response_json"]).get("text", "")
        if candidate_call and candidate_call.get("response_json"):
            candidate_text = json.loads(candidate_call["response_json"]).get("text", "")
        # Seed the simulated judge from the answer text, not random call/pair
        # ids, so replay labels are reproducible.
        judge_key = _digest(seed, task, production_text, candidate_text)
        production_ok = _bernoulli(seed, f"{judge_key}:production", QUALITY["production"].get(task, 0.8))
        candidate_ok = _bernoulli(seed, f"{judge_key}:candidate", QUALITY["candidate"].get(task, 0.8))
        similarity = _similarity(production_text, candidate_text)
        different = (
            production_ok != candidate_ok and _bernoulli(seed, f"{judge_key}:diff", 0.55)
        ) or similarity < 0.45
        if pair["a_call_id"] == pair["production_call_id"]:
            a_ok, b_ok = production_ok, candidate_ok
        else:
            a_ok, b_ok = candidate_ok, production_ok
        submit_review(
            storage,
            pair_id=pair["id"],
            reviewer=reviewer,
            a_acceptable=a_ok,
            b_acceptable=b_ok,
            same_or_different=DIFFERENT if different else SAME,
            reason=(
                "Simulated judge: acceptability differs and wording differs."
                if different
                else "Simulated judge: both answers are equally usable."
            ),
            reviewer_kind="judge",
        )
        count += 1
    return count


class _LogCapture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record.getMessage())

    @property
    def text(self) -> str:
        return "\n".join(self.records)


def _json_text(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def _fresh_database(path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(str(path) + suffix)
        if candidate.exists():
            candidate.unlink()
    path.parent.mkdir(parents=True, exist_ok=True)


def run_replay(
    settings_path: str | Path,
    *,
    count: int = 540,
    seed: int = 7,
    output_dir: str | Path | None = None,
    database: str | Path | None = None,
    verify_leaks: bool = True,
) -> dict[str, Any]:
    base = load_settings(settings_path)
    tables = load_tables(base.pricing_dir)
    price_table: PriceTable = select_table(tables, pin_version=base.pricing.pin_version)

    run_id = f"replay-{count}-{seed}-{price_table.version}"
    db_path = Path(database) if database else base.resolve(f"data/replay-{seed}-{count}.db")
    _fresh_database(db_path)

    settings = replace(
        base,
        database=str(db_path),
        providers={},
        sampling=replace(base.sampling, rate=1.0, max_per_hour=1_000_000),
        budget=replace(base.budget, daily_usd=1000.0, monthly_usd=10_000.0),
        decision=replace(
            base.decision,
            min_reviewed_pairs=min(100, count),
            min_pairs_per_task_type=min(5, max(1, count // 40)),
        ),
    )
    storage = Storage(db_path)
    storage.init()
    dataset = generate_dataset(count, seed)
    storage.set_setting(f"run:{run_id}:dataset_sha256", dataset_sha256(dataset))
    storage.set_setting(f"run:{run_id}:dataset_seed", seed)
    storage.set_setting(f"run:{run_id}:config_sha256", settings.sha256())
    storage.set_setting(f"run:{run_id}:thresholds_sha256", settings.decision.sha256())

    production = RecordingProvider(FakeProvider({"latency_ms": 3, "self_identify": True}))
    candidate = RecordingProvider(FakeProvider({"latency_ms": 2, "self_identify": True}))
    shadow = ShadowService(settings, storage, candidate, price_table).start()
    app = create_app(
        settings=settings,
        storage=storage,
        production_provider=production,
        candidate_provider=candidate,
        price_table=price_table,
        shadow_service=shadow,
        redactor=Redactor.from_settings(settings.redaction),
    )

    capture = _LogCapture()
    root_logger = logging.getLogger()
    previous_level = root_logger.level
    root_logger.addHandler(capture)
    root_logger.setLevel(logging.DEBUG)
    try:
        with TestClient(app) as client:
            for item in dataset:
                response = client.post(
                    "/v1/chat/completions",
                    json={**item["body"], "run_id": run_id},
                )
                if response.status_code != 200:
                    raise RuntimeError(
                        f"production request failed for {item['id']}: "
                        f"{response.status_code} {response.text[:300]}"
                    )
        if not shadow.wait_idle(timeout=180):
            raise RuntimeError("shadow queue did not drain")
        reviewed = auto_review(storage, run_id, seed=seed)
    finally:
        shadow.stop()
        root_logger.removeHandler(capture)
        root_logger.setLevel(previous_level)

    report = build_report(storage, settings, price_table, run_id)
    metrics = build_metrics(storage, settings, price_table, run_id)

    canaries = [secret for item in dataset for secret in item["canaries"]]
    leak_check: dict[str, Any] = {"checked": verify_leaks, "canaries": len(canaries)}
    if verify_leaks:
        candidate_text = "\n".join(_json_text(request) for request in candidate.requests)
        database_text = storage.dump_text()
        production_text = "\n".join(_json_text(request) for request in production.requests)
        leak_check.update(
            {
                "candidate_requests": all(secret not in candidate_text for secret in canaries),
                "database": all(secret not in database_text for secret in canaries),
                "logs": all(secret not in capture.text for secret in canaries),
                # The production provider legitimately receives the original
                # request, so it is checked only to show the canaries are real.
                "production_requests_contain_canaries": any(
                    secret in production_text for secret in canaries
                ),
            }
        )
        leak_check["passed"] = all(
            leak_check[key]
            for key in ("candidate_requests", "database", "logs", "production_requests_contain_canaries")
        )

    tool_proposals = sum(
        1
        for call in storage.list_calls(run_id, role="candidate")
        if call.get("tool_proposals_json")
    )

    out_dir = Path(output_dir) if output_dir else base.resolve("artifacts")
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"{run_id}.json"
    md_path = out_dir / f"{run_id}.md"
    json_path.write_text(json.dumps(report, indent=2, sort_keys=True))
    md_path.write_text(render_markdown(report))

    summary = {
        "run_id": run_id,
        "database": str(db_path),
        "requests": len(dataset),
        "reviewed_pairs": reviewed,
        "tool_proposal_records": tool_proposals,
        "decision": report["decision"]["decision"],
        "leak_check": leak_check,
        "report_json": str(json_path),
        "report_md": str(md_path),
        "caveat": metrics["caveat"],
    }
    (out_dir / f"{run_id}-summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True))
    return summary

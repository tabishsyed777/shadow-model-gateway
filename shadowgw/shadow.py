"""The shadow path.

The production response is produced and returned by the gateway before a job is
handed to this service.  Jobs run on daemon worker threads behind a bounded
queue; a candidate that is down, hangs or returns malformed output can only
create a failed shadow record.  There is deliberately no tool executor and no
tool credentials in this module: candidate tool calls are recorded as proposals.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import queue
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from .pricing import PriceTable, PricingError
from .providers import (
    MalformedProviderOutput,
    Provider,
    ProviderError,
    ProviderResult,
)
from .redaction import RedactionError, Redactor
from .settings import Settings
from .storage import Storage, utcnow


@dataclass(frozen=True)
class ShadowJob:
    request_id: str
    run_id: str
    task_type: str
    payload: dict[str, Any]
    production_call_id: str
    enqueued_at: float


class _Timeout(Exception):
    pass


def _call_with_timeout(fn: Callable[[], Any], timeout_s: float) -> Any:
    """Run ``fn`` on a daemon thread and give up after ``timeout_s``.

    A hung provider thread is abandoned (daemon) rather than joined, so it can
    never block the worker pool or process shutdown.
    """
    holder: dict[str, Any] = {}

    def target() -> None:
        try:
            holder["result"] = fn()
        except BaseException as exc:  # noqa: BLE001 - re-raised below
            holder["error"] = exc

    thread = threading.Thread(target=target, daemon=True, name="shadow-provider-call")
    thread.start()
    thread.join(timeout_s)
    if thread.is_alive():
        raise _Timeout()
    if "error" in holder:
        raise holder["error"]
    return holder.get("result")


def _normalize_tool_calls(tool_calls: Any) -> list[dict[str, Any]]:
    if tool_calls is None:
        return []
    if not isinstance(tool_calls, list):
        raise MalformedProviderOutput("tool_calls must be a list")
    out: list[dict[str, Any]] = []
    for item in tool_calls:
        if not isinstance(item, dict):
            raise MalformedProviderOutput("tool call must be an object")
        function = item.get("function")
        if not isinstance(function, dict):
            raise MalformedProviderOutput("tool call is missing function")
        name = function.get("name")
        if not isinstance(name, str) or not name:
            raise MalformedProviderOutput("tool call is missing a function name")
        arguments = function.get("arguments", "")
        if isinstance(arguments, str):
            try:
                parsed: Any = json.loads(arguments) if arguments else {}
            except json.JSONDecodeError:
                parsed = arguments
        elif isinstance(arguments, dict):
            parsed = arguments
        else:
            raise MalformedProviderOutput("tool arguments must be a string or object")
        out.append({"name": name, "arguments": parsed})
    return out


class ShadowService:
    def __init__(
        self,
        settings: Settings,
        storage: Storage,
        provider: Provider,
        price_table: PriceTable,
        *,
        model: str | None = None,
        redactor: Redactor | None = None,
    ):
        self.settings = settings
        self.storage = storage
        self.provider = provider
        self.price_table = price_table
        self.model = model or settings.candidate_model
        self.redactor = redactor or Redactor.from_settings(settings.redaction)
        self._queue: queue.Queue[ShadowJob | None] = queue.Queue(
            maxsize=max(1, settings.shadow.queue_size)
        )
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()
        self._condition = threading.Condition()
        self._pending = 0
        self._dropped = 0
        self._started = False

    # ---- lifecycle ---------------------------------------------------
    def start(self) -> "ShadowService":
        if self._started:
            return self
        self._started = True
        for index in range(max(1, self.settings.shadow.workers)):
            thread = threading.Thread(
                target=self._worker,
                name=f"shadow-worker-{index}",
                daemon=True,
            )
            thread.start()
            self._threads.append(thread)
        return self

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        for _ in self._threads:
            try:
                self._queue.put(None, timeout=1.0)
            except queue.Full:
                break
        deadline = time.monotonic() + timeout
        for thread in self._threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        self._threads.clear()
        self._started = False

    def __enter__(self) -> "ShadowService":
        return self.start()

    def __exit__(self, *_exc: Any) -> None:
        self.stop()

    # ---- public API --------------------------------------------------
    def submit(self, job: ShadowJob) -> bool:
        # Increment before enqueue so a fast worker cannot finish the job before
        # wait_idle sees it as pending.
        with self._condition:
            self._pending += 1
        try:
            self._queue.put_nowait(job)
        except queue.Full:
            with self._condition:
                self._pending = max(0, self._pending - 1)
                self._condition.notify_all()
            self._dropped += 1
            self.storage.audit("shadow_queue_full", {"request_id": job.request_id})
            return False
        return True

    @property
    def dropped(self) -> int:
        return self._dropped

    def wait_idle(self, timeout: float = 30.0) -> bool:
        deadline = time.monotonic() + timeout
        with self._condition:
            while self._pending > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
        return True

    # ---- worker ------------------------------------------------------
    def _worker(self) -> None:
        while not self._stop.is_set():
            try:
                job = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                if job is None:
                    return
                try:
                    self._process(job)
                except Exception as exc:  # noqa: BLE001 - isolation boundary
                    try:
                        self.storage.audit(
                            "shadow_worker_error",
                            {
                                "request_id": job.request_id,
                                "error_type": type(exc).__name__,
                                "error": self._safe_error(str(exc)),
                            },
                        )
                    except Exception:
                        pass
            finally:
                self._queue.task_done()
                with self._condition:
                    self._pending = max(0, self._pending - 1)
                    self._condition.notify_all()

    # ---- guards ------------------------------------------------------
    def enabled(self) -> bool:
        if not self.settings.shadow.enabled:
            return False
        return bool(self.storage.get_setting("shadow_enabled", True))

    def _budget_ok(self, payload: dict[str, Any]) -> tuple[bool, str]:
        now = datetime.now(timezone.utc)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        month_start = day_start.replace(day=1)
        spent_day = self.storage.spend_since(day_start.isoformat(timespec="milliseconds"))
        spent_month = self.storage.spend_since(month_start.isoformat(timespec="milliseconds"))
        prompt_estimate = len(json.dumps(payload, default=str)) // 4
        try:
            estimate = self.price_table.cost(
                self.model,
                prompt_estimate,
                self.settings.shadow.estimate_output_tokens,
            )
        except PricingError:
            estimate = 0.0
        if spent_day + estimate > self.settings.budget.daily_usd:
            return False, "daily_budget"
        if spent_month + estimate > self.settings.budget.monthly_usd:
            return False, "monthly_budget"
        return True, ""

    # ---- processing --------------------------------------------------
    def _process(self, job: ShadowJob) -> None:
        if not self.enabled():
            self.storage.audit("shadow_skipped", {"request_id": job.request_id, "reason": "kill_switch"})
            return
        budget_ok, budget_reason = self._budget_ok(job.payload)
        if not budget_ok:
            self.storage.audit(
                "shadow_skipped", {"request_id": job.request_id, "reason": budget_reason}
            )
            return

        # Fail closed: nothing unredacted may reach the candidate.
        try:
            safe_payload = self.redactor.redact_value(job.payload)
        except RedactionError as exc:
            # Do not persist the exception text: a redaction failure means we
            # cannot prove the text is safe.
            self.storage.audit(
                "redaction_failed",
                {"request_id": job.request_id, "error_type": type(exc).__name__},
            )
            self._insert_failure(
                job,
                status="redaction_failed",
                error="redaction failed; payload withheld",
                latency_ms=0.0,
            )
            return

        started = time.perf_counter()
        attempts = 0
        failed_cost = 0.0
        result: ProviderResult | None = None
        status = "ok"
        error: str | None = None
        timed_out = False
        timeout_s = self.settings.shadow.timeout_ms / 1000.0

        for attempt in range(self.settings.shadow.max_retries + 1):
            attempts = attempt + 1
            try:
                result = _call_with_timeout(
                    lambda: self.provider.complete(
                        safe_payload, self.model, timeout_s, job.task_type
                    ),
                    timeout_s,
                )
                break
            except _Timeout:
                timed_out = True
                status = "timeout"
                error = f"candidate timed out after {self.settings.shadow.timeout_ms}ms"
                break
            except MalformedProviderOutput as exc:
                status = "malformed"
                error = str(exc)
                break
            except ProviderError as exc:
                failed_cost += self._usage_cost(exc.usage)
                status = "failed"
                error = str(exc)
                if attempt < self.settings.shadow.max_retries:
                    time.sleep(self.settings.shadow.retry_backoff_ms / 1000.0)
            except Exception as exc:  # noqa: BLE001 - candidate must not break production
                status = "failed"
                error = f"{type(exc).__name__}: {exc}"
                break

        latency_ms = (time.perf_counter() - started) * 1000.0
        if timed_out:
            # Timeouts are censored at the configured timeout for tail metrics.
            latency_ms = float(self.settings.shadow.timeout_ms)

        if result is None:
            self._insert_failure(
                job,
                status=status,
                error=error or "candidate failed",
                latency_ms=latency_ms,
                attempts=attempts,
                cost=failed_cost,
                timed_out=timed_out,
            )
            return

        try:
            if not isinstance(result.text, str):
                raise MalformedProviderOutput("candidate text is not a string")
            proposals = _normalize_tool_calls(result.tool_calls)
            prompt_tokens = int(result.prompt_tokens)
            completion_tokens = int(result.completion_tokens)
            if prompt_tokens < 0 or completion_tokens < 0:
                raise MalformedProviderOutput("negative token counts")
            cost = self.price_table.cost(self.model, prompt_tokens, completion_tokens)
            safe_response = self.redactor.redact_value(
                {"text": result.text, "tool_calls": result.tool_calls}
            )
            safe_proposals = self.redactor.redact_value(proposals)
        except (MalformedProviderOutput, PricingError, RedactionError, ValueError, TypeError) as exc:
            status = "malformed" if isinstance(exc, MalformedProviderOutput) else "failed"
            # A malformed answer still consumed tokens; count its spend.
            failed_cost += self._usage_cost(
                {
                    "prompt_tokens": getattr(result, "prompt_tokens", 0),
                    "completion_tokens": getattr(result, "completion_tokens", 0),
                }
            )
            self._insert_failure(
                job,
                status=status,
                error=str(exc),
                latency_ms=latency_ms,
                attempts=attempts,
                cost=failed_cost,
            )
            return

        call_id = uuid.uuid4().hex
        self.storage.insert_call(
            {
                "id": call_id,
                "request_id": job.request_id,
                "run_id": job.run_id,
                "role": "candidate",
                "model": self.model,
                "ts": utcnow(),
                "status": "ok",
                "latency_ms": latency_ms,
                "timed_out": 0,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "cost_usd": cost + failed_cost,
                "attempts": attempts,
                "price_table_version": self.price_table.version,
                **self._price_fields(),
                "response_json": safe_response,
                "tool_proposals_json": safe_proposals or None,
                "error": None,
            }
        )
        self._create_pair(job, call_id)

    def _price_fields(self) -> dict[str, float | None]:
        price = self.price_table.models.get(self.model)
        return {
            "input_price_per_1m": price.input_per_1m if price else None,
            "output_price_per_1m": price.output_per_1m if price else None,
        }

    def _usage_cost(self, usage: dict[str, int]) -> float:
        try:
            return self.price_table.cost(
                self.model,
                int(usage.get("prompt_tokens", 0)),
                int(usage.get("completion_tokens", 0)),
            )
        except (PricingError, TypeError, ValueError):
            return 0.0

    def _safe_error(self, error: str | None) -> str:
        text = (error or "candidate failed")[:500]
        try:
            return self.redactor.redact_text(text)
        except RedactionError:
            return "candidate failed (error text withheld)"

    def _insert_failure(
        self,
        job: ShadowJob,
        *,
        status: str,
        error: str | None,
        latency_ms: float,
        attempts: int = 1,
        cost: float = 0.0,
        timed_out: bool = False,
    ) -> None:
        self.storage.insert_call(
            {
                "id": uuid.uuid4().hex,
                "request_id": job.request_id,
                "run_id": job.run_id,
                "role": "candidate",
                "model": self.model,
                "ts": utcnow(),
                "status": status,
                "latency_ms": latency_ms,
                "timed_out": 1 if timed_out else 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "cost_usd": cost,
                "attempts": attempts,
                "price_table_version": self.price_table.version,
                **self._price_fields(),
                "response_json": None,
                "tool_proposals_json": None,
                "error": self._safe_error(error),
            }
        )

    def _create_pair(self, job: ShadowJob, candidate_call_id: str) -> None:
        if self.storage.get_call(job.production_call_id) is None:
            self.storage.audit(
                "pair_skipped", {"request_id": job.request_id, "reason": "production call not stored"}
            )
            return
        # Deterministic pair id keeps blind A/B order and simulated review
        # reproducible for a given run. It is still opaque to reviewers.
        pair_id = hashlib.sha256(f"{job.run_id}:{job.request_id}".encode()).hexdigest()[:32]
        order_key = hmac.new(
            str(self.settings.sampling.seed).encode(),
            pair_id.encode(),
            hashlib.sha256,
        ).hexdigest()
        if int(order_key, 16) % 2 == 0:
            a_call_id, b_call_id = job.production_call_id, candidate_call_id
        else:
            a_call_id, b_call_id = candidate_call_id, job.production_call_id
        self.storage.create_pair(
            {
                "id": pair_id,
                "run_id": job.run_id,
                "request_id": job.request_id,
                "production_call_id": job.production_call_id,
                "candidate_call_id": candidate_call_id,
                "a_call_id": a_call_id,
                "b_call_id": b_call_id,
                "task_type": job.task_type,
                "order_key": order_key,
            }
        )

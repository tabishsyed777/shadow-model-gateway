"""HTTP gateway and operator API."""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .metrics import build_metrics
from .pricing import PriceTable, PricingError
from .providers import Provider, ProviderError, ProviderResult
from .redaction import RedactionError, Redactor
from .report import build_report, render_markdown
from .review import next_blind_pair, submit_review
from .sampling import decide_sampling
from .settings import Settings
from .shadow import ShadowJob, ShadowService
from .storage import Storage, utcnow

GATEWAY_ONLY_FIELDS = {"task_type", "run_id", "metadata"}


def _provider_request(body: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in body.items() if key not in GATEWAY_ONLY_FIELDS}


def _error(message: str, status: int = 400) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"message": message}})


def _complete_with_retries(
    provider: Provider,
    payload: dict[str, Any],
    model: str,
    *,
    task_type: str,
    retries: int,
    backoff_ms: int,
    timeout_s: float = 30.0,
    price_table: PriceTable | None = None,
) -> tuple[ProviderResult, int, float]:
    attempts = 0
    failed_cost = 0.0
    last: Exception | None = None
    for attempt in range(retries + 1):
        attempts = attempt + 1
        try:
            return provider.complete(payload, model, timeout_s, task_type), attempts, failed_cost
        except ProviderError as exc:
            last = exc
            if price_table is not None and exc.usage:
                try:
                    failed_cost += price_table.cost(
                        model,
                        int(exc.usage.get("prompt_tokens", 0)),
                        int(exc.usage.get("completion_tokens", 0)),
                    )
                except (PricingError, TypeError, ValueError):
                    pass
            if attempt < retries:
                time.sleep(backoff_ms / 1000.0)
        except Exception as exc:  # noqa: BLE001
            last = exc
            break
    raise ProviderError(f"production provider failed: {last}") from last


def create_app(
    *,
    settings: Settings,
    storage: Storage,
    production_provider: Provider,
    candidate_provider: Provider,
    price_table: PriceTable,
    shadow_service: ShadowService,
    redactor: Redactor | None = None,
) -> FastAPI:
    redactor = redactor or Redactor.from_settings(settings.redaction)
    app = FastAPI(title="Shadow Model Gateway", version="0.1.0")
    from .access import OperatorAccess
    app.add_middleware(OperatorAccess)
    app.state.settings = settings
    app.state.storage = storage
    app.state.production_provider = production_provider
    app.state.candidate_provider = candidate_provider
    app.state.price_table = price_table
    app.state.shadow_service = shadow_service

    web_dir = Path(__file__).parent / "web"
    if (web_dir / "index.html").exists():
        app.mount("/static", StaticFiles(directory=web_dir), name="static")

        @app.get("/", response_class=HTMLResponse)
        def index() -> HTMLResponse:
            return HTMLResponse((web_dir / "index.html").read_text())

    # ---- production gateway -----------------------------------------
    @app.post("/v1/chat/completions")
    def chat_completions(body: dict[str, Any] = Body(...)) -> Any:
        if not isinstance(body.get("messages"), list):
            return _error("messages must be a list")
        request_id = uuid.uuid4().hex
        run_id = str(body.get("run_id") or "live")
        task_type = str(body.get("task_type") or "general")
        metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
        payload = _provider_request(body)

        sampling = decide_sampling(
            settings.sampling,
            storage,
            request_id=request_id,
            task_type=task_type,
        )

        started = time.perf_counter()
        try:
            result, attempts, failed_cost = _complete_with_retries(
                production_provider,
                payload,
                settings.production_model,
                task_type=task_type,
                retries=settings.shadow.max_retries,
                backoff_ms=settings.shadow.retry_backoff_ms,
                price_table=price_table,
            )
        except ProviderError as exc:
            return _error(str(exc), status=502)
        latency_ms = (time.perf_counter() - started) * 1000.0

        try:
            cost = price_table.cost(
                settings.production_model, result.prompt_tokens, result.completion_tokens
            ) + failed_cost
        except PricingError:
            cost = failed_cost
        price = price_table.models.get(settings.production_model)

        # Everything stored is redacted first. A redaction failure stores a stub,
        # never the original payload.
        try:
            safe_request = redactor.redact_value(payload)
        except RedactionError:
            safe_request = {"redaction": "failed"}
        try:
            safe_response = redactor.redact_value(
                {"text": result.text, "tool_calls": result.tool_calls}
            )
        except RedactionError:
            safe_response = {"redaction": "failed"}
        try:
            safe_metadata = redactor.redact_value(
                {"task_type": task_type, "client": metadata}
            )
        except RedactionError:
            safe_metadata = {"redaction": "failed"}

        production_call_id = uuid.uuid4().hex
        try:
            storage.insert_request(
                request_id=request_id,
                run_id=run_id,
                task_type=task_type,
                request=safe_request,
                metadata=safe_metadata,
                sampling_decision=sampling.label,
            )
            storage.insert_call(
                {
                    "id": production_call_id,
                    "request_id": request_id,
                    "run_id": run_id,
                    "role": "production",
                    "model": settings.production_model,
                    "ts": utcnow(),
                    "status": "ok",
                    "latency_ms": latency_ms,
                    "timed_out": 0,
                    "prompt_tokens": result.prompt_tokens,
                    "completion_tokens": result.completion_tokens,
                    "cost_usd": cost,
                    "attempts": attempts,
                    "price_table_version": price_table.version,
                    "input_price_per_1m": price.input_per_1m if price else None,
                    "output_price_per_1m": price.output_per_1m if price else None,
                    "response_json": safe_response,
                    "tool_proposals_json": None,
                    "error": None,
                }
            )
        except Exception:  # storage must never break the production response
            pass

        if sampling.sampled and settings.shadow.enabled:
            shadow_service.submit(
                ShadowJob(
                    request_id=request_id,
                    run_id=run_id,
                    task_type=task_type,
                    payload=payload,
                    production_call_id=production_call_id,
                    enqueued_at=time.perf_counter(),
                )
            )

        # Return the production provider's response unchanged.
        return JSONResponse(content=result.raw)

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {
            "ok": True,
            "shadow_enabled": shadow_service.enabled(),
            "production_model": settings.production_model,
            "candidate_model": settings.candidate_model,
        }

    # ---- blind review -------------------------------------------------
    @app.get("/api/review/next")
    def review_next() -> dict[str, Any]:
        pair = next_blind_pair(
            storage, [settings.production_model, settings.candidate_model]
        )
        return {"pair": pair}

    @app.post("/api/review/{pair_id}")
    def review_submit(pair_id: str, body: dict[str, Any] = Body(...)) -> Any:
        if not isinstance(body.get("a_acceptable"), bool) or not isinstance(
            body.get("b_acceptable"), bool
        ):
            return _error("a_acceptable and b_acceptable must be booleans")
        try:
            review = submit_review(
                storage,
                pair_id=pair_id,
                reviewer=str(body.get("reviewer", "")),
                a_acceptable=body["a_acceptable"],
                b_acceptable=body["b_acceptable"],
                same_or_different=str(body.get("same_or_different", "")),
                reason=str(body.get("reason", "")),
            )
        except ValueError as exc:
            return _error(str(exc))
        return {"ok": True, "review_id": review["id"]}

    # ---- dashboard / decision ----------------------------------------
    def _run_id(run_id: str | None) -> str:
        return run_id or "live"

    @app.get("/api/dashboard")
    def dashboard(
        task_type: str | None = Query(default=None),
        run_id: str | None = Query(default=None),
    ) -> dict[str, Any]:
        metrics = build_metrics(
            storage, settings, price_table, _run_id(run_id), task_type=task_type
        )
        return {"metrics": metrics}

    @app.get("/api/decision")
    def decision(
        task_type: str | None = Query(default=None),
        run_id: str | None = Query(default=None),
    ) -> dict[str, Any]:
        report = build_report(
            storage, settings, price_table, _run_id(run_id), task_type=task_type
        )
        return report

    @app.get("/api/report")
    def report(
        format: str = Query(default="json", pattern="^(json|md)$"),
        task_type: str | None = Query(default=None),
        run_id: str | None = Query(default=None),
    ) -> Any:
        built = build_report(
            storage, settings, price_table, _run_id(run_id), task_type=task_type
        )
        if format == "md":
            return HTMLResponse(
                "<pre>" + render_markdown(built).replace("&", "&amp;").replace("<", "&lt;") + "</pre>"
            )
        return built

    # ---- admin --------------------------------------------------------
    @app.get("/api/admin/status")
    def admin_status() -> dict[str, Any]:
        return {
            "shadow_enabled": shadow_service.enabled(),
            "queue_dropped": shadow_service.dropped,
            "audit": storage.list_audit(50),
        }

    @app.post("/api/admin/kill-switch")
    def kill_switch(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
        enabled = body.get("enabled")
        if not isinstance(enabled, bool):
            raise HTTPException(status_code=422, detail="enabled must be a JSON boolean")
        storage.set_setting("shadow_enabled", enabled)
        storage.audit("kill_switch", {"enabled": enabled})
        return {"shadow_enabled": enabled}

    return app

"""Reproducible decision reports (JSON + Markdown)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from .decision import decide
from .metrics import build_metrics
from .pricing import PriceTable
from .settings import Settings
from .storage import Storage


def build_report(
    storage: Storage,
    settings: Settings,
    price_table: PriceTable,
    run_id: str,
    *,
    task_type: str | None = None,
) -> dict[str, Any]:
    metrics = build_metrics(storage, settings, price_table, run_id, task_type=task_type)
    decision = decide(metrics, settings.decision)
    requests = storage.list_requests(run_id)
    sampled = [request for request in requests if request["sampling_decision"] == "sampled"]
    prereg_config = storage.get_setting(f"run:{run_id}:config_sha256")
    prereg_thresholds = storage.get_setting(f"run:{run_id}:thresholds_sha256")
    manifest = {
        "project": settings.project,
        "run_id": run_id,
        "task_type_filter": task_type,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "config_sha256": settings.sha256(),
        "effective_config": settings.canonical(),
        "thresholds_sha256": settings.decision.sha256(),
        "preregistered_config_sha256": prereg_config,
        "preregistered_thresholds_sha256": prereg_thresholds,
        "config_matches_preregistration": (
            None if prereg_config is None else prereg_config == settings.sha256()
        ),
        "thresholds_match_preregistration": (
            None if prereg_thresholds is None else prereg_thresholds == settings.decision.sha256()
        ),
        "price_table_version": price_table.version,
        "price_table_sha256": price_table.sha256(),
        "production_model": settings.production_model,
        "candidate_model": settings.candidate_model,
        "dataset_sha256": storage.get_setting(f"run:{run_id}:dataset_sha256"),
        "dataset_seed": storage.get_setting(f"run:{run_id}:dataset_seed"),
        "request_count": len(requests),
        "sampled_requests": len(sampled),
        "reviewed_pairs": metrics["pairs"]["reviewed"],
        "caveat": (
            "Fake-provider results prove the pipeline, not real model quality. "
            "Thresholds were fixed before the run; this report is reproducible from "
            "the dataset hash, config hash, price table version and seed."
        ),
    }
    return {
        "manifest": manifest,
        "metrics": metrics,
        "decision": decision,
    }


def _fmt(value: Any) -> str:
    if value is None:
        return "undefined"
    if isinstance(value, float):
        return f"{value:.6f}".rstrip("0").rstrip(".")
    return str(value)


def _pct(value: Any) -> str:
    return "undefined" if value is None else f"{value * 100:.1f}%"


def render_markdown(report: dict[str, Any]) -> str:
    manifest = report["manifest"]
    metrics = report["metrics"]
    decision = report["decision"]
    production = metrics["production"]
    candidate = metrics["candidate"]
    comparison = metrics["paired_comparison"]
    ci = comparison["bootstrap_ci"]

    lines: list[str] = []
    lines.append(f"# Shadow decision report: {manifest['run_id']}")
    lines.append("")
    lines.append(f"**Decision: {decision['decision']}**")
    lines.append("")
    if decision["reasons"]:
        for reason in decision["reasons"]:
            lines.append(f"- {reason}")
        lines.append("")
    lines.append("## Models")
    lines.append("")
    lines.append(f"- Production: `{manifest['production_model']}`")
    lines.append(f"- Candidate: `{manifest['candidate_model']}`")
    lines.append(f"- Price table: `{manifest['price_table_version']}`")
    lines.append(f"- Task type filter: `{manifest['task_type_filter'] or 'all'}`")
    lines.append("")
    lines.append("## Headline metrics")
    lines.append("")
    lines.append("| Metric | Production | Candidate |")
    lines.append("|---|---:|---:|")
    lines.append(f"| Calls | {production['calls']} | {candidate['calls']} |")
    lines.append(f"| Failures (incl. timeouts) | {production['failed']} | {candidate['failed']} |")
    lines.append(f"| Timeouts | {production['timeouts']} | {candidate['timeouts']} |")
    lines.append(f"| Spend (USD) | {_fmt(production['spend_usd'])} | {_fmt(candidate['spend_usd'])} |")
    lines.append(f"| Accepted answers | {production['accepted_answers']} | {candidate['accepted_answers']} |")
    lines.append(
        f"| Cost per accepted answer (USD) | {_fmt(production['cost_per_accepted_usd'])} | {_fmt(candidate['cost_per_accepted_usd'])} |"
    )
    lines.append(f"| p95 latency (ms) | {_fmt(production['latency_ms']['p95'])} | {_fmt(candidate['latency_ms']['p95'])} |")
    lines.append(
        f"| Mean slowest 5% (ms) | {_fmt(production['latency_ms']['mean_slowest_5pct'])} | {_fmt(candidate['latency_ms']['mean_slowest_5pct'])} |"
    )
    lines.append("")
    lines.append("## Review")
    lines.append("")
    lines.append(f"- Created pairs: {metrics['pairs']['created']}")
    lines.append(f"- Reviewed pairs: {metrics['pairs']['reviewed']}")
    lines.append(f"- Materially different: {metrics['pairs']['materially_different']}")
    lines.append(f"- Disagreement rate: {_pct(metrics['pairs']['disagreement_rate'])}")
    lines.append(
        f"- Paired acceptability delta (candidate - production): {_fmt(comparison['mean_acceptability_delta'])}"
    )
    lines.append(
        f"- Bootstrap {int(ci['level'] * 100)}% CI: [{_fmt(ci['low'])}, {_fmt(ci['high'])}]"
        f" ({ci['samples']} samples, seed {ci['seed']})"
    )
    lines.append(
        f"- Candidate wins / ties / losses: {comparison['candidate_wins']} / {comparison['ties']} / {comparison['candidate_losses']}"
    )
    costs = metrics["review_costs"]
    lines.append(
        f"- Reviewer cost (USD): {_fmt(costs['reviewer_usd'])}; judge cost (USD): {_fmt(costs['judge_usd'])}; separate from model spend"
    )
    lines.append("")
    lines.append("## Per task type")
    lines.append("")
    lines.append("| Task type | Pairs | Reviewed | Disagreement | Mean delta |")
    lines.append("|---|---:|---:|---:|---:|")
    for task, block in sorted(metrics["pairs"]["per_task_type"].items()):
        lines.append(
            f"| {task} | {block['pairs']} | {block['reviewed']} | {_pct(block['disagreement_rate'])} | {_fmt(block['mean_delta'])} |"
        )
    lines.append("")
    lines.append("## Decision checks")
    lines.append("")
    lines.append("| Check | Value | Threshold | Pass |")
    lines.append("|---|---:|---:|---|")
    for name, check in decision["checks"].items():
        value = check.get("value", check.get("ci_low"))
        threshold = check.get("threshold", check.get("noninferiority_margin"))
        lines.append(f"| {name} | {_fmt(value)} | {_fmt(threshold)} | {check['pass']} |")
    lines.append("")
    lines.append("## Manifest")
    lines.append("")
    for key, value in manifest.items():
        if isinstance(value, (dict, list)):
            value = json.dumps(value, sort_keys=True)
        lines.append(f"- `{key}`: {value}")
    lines.append("")
    lines.append(f"> {manifest['caveat']}")
    lines.append("")
    return "\n".join(lines)

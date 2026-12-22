"""Typed configuration loaded from YAML.

Every path in the YAML is resolved relative to the project root (the parent of
the ``config/`` directory) unless it is already absolute.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class ProviderSettings:
    kind: str = "fake"
    base_url: str | None = None
    api_key_env: str | None = None
    behavior: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PricingSettings:
    table_dir: str = "config/prices"
    pin_version: str | None = None


@dataclass(frozen=True)
class ShadowSettings:
    enabled: bool = True
    timeout_ms: int = 300
    queue_size: int = 1000
    workers: int = 2
    max_retries: int = 2
    retry_backoff_ms: int = 5
    estimate_output_tokens: int = 256


@dataclass(frozen=True)
class SamplingSettings:
    rate: float = 1.0
    seed: int = 7
    max_per_hour: int = 5000
    include_task_types: tuple[str, ...] = ()
    exclude_task_types: tuple[str, ...] = ()


@dataclass(frozen=True)
class BudgetSettings:
    daily_usd: float = 5.0
    monthly_usd: float = 50.0


@dataclass(frozen=True)
class ReviewSettings:
    reviewer_cost_per_review: float = 0.75
    judge_cost_per_answer: float = 0.002


@dataclass(frozen=True)
class DecisionThresholds:
    min_reviewed_pairs: int = 100
    min_pairs_per_task_type: int = 10
    required_task_types: tuple[str, ...] = (
        "qa",
        "summarization",
        "extraction",
        "tool_use",
        "adversarial_pii",
    )
    noninferiority_margin: float = 0.05
    max_disagreement_rate: float = 0.30
    max_cost_ratio: float = 0.60
    max_p95_latency_ratio: float = 1.50
    max_candidate_failure_rate: float = 0.05
    bootstrap_samples: int = 2000
    ci_level: float = 0.95
    seed: int = 11

    def canonical(self) -> dict[str, Any]:
        out = asdict(self)
        for key, value in list(out.items()):
            if isinstance(value, tuple):
                out[key] = list(value)
        return out

    def sha256(self) -> str:
        blob = json.dumps(self.canonical(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode()).hexdigest()


@dataclass(frozen=True)
class CustomPattern:
    name: str
    pattern: str
    flags: str = ""


@dataclass(frozen=True)
class RedactionSettings:
    custom_patterns: tuple[CustomPattern, ...] = ()
    max_depth: int = 64


@dataclass(frozen=True)
class Settings:
    root: Path = field(default_factory=Path.cwd)
    project: str = "shadow-model-gateway"
    database: str = "data/shadow.db"
    production_model: str = "prod-large"
    candidate_model: str = "cand-small"
    providers: dict[str, ProviderSettings] = field(default_factory=dict)
    pricing: PricingSettings = field(default_factory=PricingSettings)
    shadow: ShadowSettings = field(default_factory=ShadowSettings)
    sampling: SamplingSettings = field(default_factory=SamplingSettings)
    budget: BudgetSettings = field(default_factory=BudgetSettings)
    retention_days: int = 30
    review: ReviewSettings = field(default_factory=ReviewSettings)
    decision: DecisionThresholds = field(default_factory=DecisionThresholds)
    redaction: RedactionSettings = field(default_factory=RedactionSettings)
    source_path: Path | None = None

    # ---- path helpers -------------------------------------------------
    def resolve(self, value: str | Path) -> Path:
        path = Path(value)
        return path if path.is_absolute() else (self.root / path)

    @property
    def database_path(self) -> Path:
        return self.resolve(self.database)

    @property
    def pricing_dir(self) -> Path:
        return self.resolve(self.pricing.table_dir)

    # ---- reproducibility ---------------------------------------------
    def canonical(self) -> dict[str, Any]:
        data = {
            "project": self.project,
            "production_model": self.production_model,
            "candidate_model": self.candidate_model,
            "providers": {
                name: asdict(provider) for name, provider in sorted(self.providers.items())
            },
            "pricing": asdict(self.pricing),
            "shadow": asdict(self.shadow),
            "sampling": {
                **asdict(self.sampling),
                "include_task_types": list(self.sampling.include_task_types),
                "exclude_task_types": list(self.sampling.exclude_task_types),
            },
            "budget": asdict(self.budget),
            "retention_days": self.retention_days,
            "review": asdict(self.review),
            "decision": self.decision.canonical(),
            "redaction": {
                "max_depth": self.redaction.max_depth,
                "custom_patterns": [asdict(p) for p in self.redaction.custom_patterns],
            },
        }
        return data

    def sha256(self) -> str:
        blob = json.dumps(self.canonical(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode()).hexdigest()


def _tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(str(v) for v in value)


def load_settings(path: str | Path) -> Settings:
    source = Path(path).resolve()
    raw = yaml.safe_load(source.read_text()) or {}
    root = source.parent.parent if source.parent.name == "config" else source.parent

    providers = {
        name: ProviderSettings(
            kind=str(cfg.get("kind", "fake")),
            base_url=cfg.get("base_url"),
            api_key_env=cfg.get("api_key_env"),
            behavior=dict(cfg.get("behavior") or {}),
        )
        for name, cfg in (raw.get("providers") or {}).items()
    }

    pricing_raw = raw.get("pricing") or {}
    shadow_raw = raw.get("shadow") or {}
    sampling_raw = raw.get("sampling") or {}
    budget_raw = raw.get("budget") or {}
    review_raw = raw.get("review") or {}
    decision_raw = raw.get("decision") or {}
    redaction_raw = raw.get("redaction") or {}

    custom = tuple(
        CustomPattern(
            name=str(item["name"]),
            pattern=str(item["pattern"]),
            flags=str(item.get("flags", "")),
        )
        for item in (redaction_raw.get("custom_patterns") or [])
    )

    return Settings(
        root=root,
        project=str(raw.get("project", "shadow-model-gateway")),
        database=str(raw.get("database", "data/shadow.db")),
        production_model=str(raw.get("production_model", "prod-large")),
        candidate_model=str(raw.get("candidate_model", "cand-small")),
        providers=providers,
        pricing=PricingSettings(
            table_dir=str(pricing_raw.get("table_dir", "config/prices")),
            pin_version=(
                str(pricing_raw["pin_version"])
                if pricing_raw.get("pin_version") is not None
                else None
            ),
        ),
        shadow=ShadowSettings(**shadow_raw),
        sampling=SamplingSettings(
            rate=float(sampling_raw.get("rate", 1.0)),
            seed=int(sampling_raw.get("seed", 7)),
            max_per_hour=int(sampling_raw.get("max_per_hour", 5000)),
            include_task_types=_tuple(sampling_raw.get("include_task_types")),
            exclude_task_types=_tuple(sampling_raw.get("exclude_task_types")),
        ),
        budget=BudgetSettings(**budget_raw),
        retention_days=int(raw.get("retention_days", 30)),
        review=ReviewSettings(**review_raw),
        decision=DecisionThresholds(
            **{
                **decision_raw,
                "required_task_types": _tuple(
                    decision_raw.get("required_task_types", DecisionThresholds().required_task_types)
                ),
            }
        ),
        redaction=RedactionSettings(
            custom_patterns=custom,
            max_depth=int(redaction_raw.get("max_depth", 64)),
        ),
        source_path=source,
    )

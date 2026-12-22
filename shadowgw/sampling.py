"""Deterministic sampling controls."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .settings import SamplingSettings
from .storage import Storage


@dataclass(frozen=True)
class SamplingDecision:
    sampled: bool
    reason: str

    @property
    def label(self) -> str:
        return "sampled" if self.sampled else f"skipped:{self.reason}"


def deterministic_fraction(seed: int, request_id: str) -> float:
    digest = hashlib.sha256(f"{seed}:{request_id}".encode()).hexdigest()
    return int(digest[:16], 16) / float(0xFFFFFFFFFFFFFFFF)


def decide_sampling(
    settings: SamplingSettings,
    storage: Storage,
    *,
    request_id: str,
    task_type: str,
    now: datetime | None = None,
) -> SamplingDecision:
    if settings.include_task_types and task_type not in settings.include_task_types:
        return SamplingDecision(False, "task_type_not_included")
    if task_type in settings.exclude_task_types:
        return SamplingDecision(False, "task_type_excluded")
    if deterministic_fraction(settings.seed, request_id) >= settings.rate:
        return SamplingDecision(False, "rate")
    now = now or datetime.now(timezone.utc)
    hour_ago = (now - timedelta(hours=1)).isoformat(timespec="milliseconds")
    if storage.count_sampled_since(hour_ago) >= settings.max_per_hour:
        return SamplingDecision(False, "hourly_cap")
    return SamplingDecision(True, "sampled")

"""Versioned model price tables.

A price table is a YAML file with a version, an effective date and per-model
input/output prices per million tokens. Runs pin a version so a report stays
reproducible after prices change.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Iterable

import yaml


class PricingError(Exception):
    pass


@dataclass(frozen=True)
class ModelPrice:
    input_per_1m: float
    output_per_1m: float


@dataclass(frozen=True)
class PriceTable:
    version: str
    effective_date: date
    currency: str
    models: dict[str, ModelPrice]

    def cost(self, model: str, input_tokens: int, output_tokens: int) -> float:
        if model not in self.models:
            raise PricingError(f"no price for model {model!r} in price table {self.version}")
        price = self.models[model]
        return round(
            (input_tokens / 1_000_000) * price.input_per_1m
            + (output_tokens / 1_000_000) * price.output_per_1m,
            10,
        )

    def canonical(self) -> dict:
        return {
            "version": self.version,
            "effective_date": self.effective_date.isoformat(),
            "currency": self.currency,
            "models": {
                name: {
                    "input_per_1m": price.input_per_1m,
                    "output_per_1m": price.output_per_1m,
                }
                for name, price in sorted(self.models.items())
            },
        }

    def sha256(self) -> str:
        blob = json.dumps(self.canonical(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode()).hexdigest()


def _parse_table(path: Path) -> PriceTable:
    raw = yaml.safe_load(path.read_text()) or {}
    try:
        version = str(raw["version"])
        effective = date.fromisoformat(str(raw["effective_date"]))
        models = {
            str(name): ModelPrice(
                input_per_1m=float(cfg["input_per_1m"]),
                output_per_1m=float(cfg["output_per_1m"]),
            )
            for name, cfg in (raw.get("models") or {}).items()
        }
    except (KeyError, TypeError, ValueError) as exc:
        raise PricingError(f"invalid price table {path}: {exc}") from exc
    if not models:
        raise PricingError(f"price table {path} has no models")
    return PriceTable(
        version=version,
        effective_date=effective,
        currency=str(raw.get("currency", "USD")),
        models=models,
    )


def load_tables(directory: str | Path) -> list[PriceTable]:
    directory = Path(directory)
    if not directory.exists():
        raise PricingError(f"price table directory does not exist: {directory}")
    tables = [_parse_table(path) for path in sorted(directory.glob("*.yaml"))]
    if not tables:
        raise PricingError(f"no price tables in {directory}")
    seen: set[str] = set()
    for table in tables:
        if table.version in seen:
            raise PricingError(f"duplicate price table version {table.version}")
        seen.add(table.version)
    return sorted(tables, key=lambda table: (table.effective_date, table.version))


def select_table(
    tables: Iterable[PriceTable],
    *,
    at: date | None = None,
    pin_version: str | None = None,
) -> PriceTable:
    tables = list(tables)
    if pin_version is not None:
        for table in tables:
            if table.version == pin_version:
                return table
        raise PricingError(f"pinned price table version not found: {pin_version}")
    at = at or date.today()
    eligible = [table for table in tables if table.effective_date <= at]
    if not eligible:
        raise PricingError(f"no price table effective on {at.isoformat()}")
    return max(eligible, key=lambda table: (table.effective_date, table.version))

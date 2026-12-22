from __future__ import annotations

import itertools
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from shadowgw.gateway import create_app
from shadowgw.pricing import PriceTable, load_tables, select_table
from shadowgw.providers import FakeProvider, Provider
from shadowgw.redaction import Redactor
from shadowgw.settings import Settings, load_settings
from shadowgw.shadow import ShadowService
from shadowgw.storage import Storage

CONFIG = Path(__file__).resolve().parents[1] / "config" / "shadow.yaml"
_counter = itertools.count()


@dataclass
class Harness:
    app: Any
    storage: Storage
    shadow: ShadowService
    production: Provider
    candidate: Provider
    price_table: PriceTable
    settings: Settings

    def client(self) -> TestClient:
        return TestClient(self.app)


@pytest.fixture(scope="session")
def price_table() -> PriceTable:
    settings = load_settings(CONFIG)
    return select_table(load_tables(settings.pricing_dir), pin_version=settings.pricing.pin_version)


@pytest.fixture
def base_settings(tmp_path: Path) -> Settings:
    settings = load_settings(CONFIG)
    unique = next(_counter)
    return replace(
        settings,
        database=str(tmp_path / f"test-{unique}.db"),
        sampling=replace(settings.sampling, rate=1.0, max_per_hour=100000),
        shadow=replace(settings.shadow, timeout_ms=120, max_retries=1, retry_backoff_ms=1),
        budget=replace(settings.budget, daily_usd=1000.0, monthly_usd=10000.0),
    )


@pytest.fixture
def harness_factory(base_settings: Settings, price_table: PriceTable):
    created: list[Harness] = []

    def factory(
        *,
        production: Provider | None = None,
        candidate: Provider | None = None,
        settings: Settings | None = None,
        price: PriceTable | None = None,
        redactor: Redactor | None = None,
    ) -> Harness:
        if settings is None:
            settings = replace(
                base_settings,
                database=str(base_settings.database_path.parent / f"harness-{next(_counter)}.db"),
            )
        storage = Storage(settings.database_path)
        storage.init()
        production = production or FakeProvider({})
        candidate = candidate or FakeProvider({})
        table = price or price_table
        shadow = ShadowService(
            settings, storage, candidate, table, redactor=redactor
        ).start()
        app = create_app(
            settings=settings,
            storage=storage,
            production_provider=production,
            candidate_provider=candidate,
            price_table=table,
            shadow_service=shadow,
            redactor=redactor,
        )
        harness = Harness(app, storage, shadow, production, candidate, table, settings)
        created.append(harness)
        return harness

    yield factory
    for harness in created:
        harness.shadow.stop()

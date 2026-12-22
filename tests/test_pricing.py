from __future__ import annotations

from datetime import date

import pytest

from shadowgw.pricing import (
    ModelPrice,
    PriceTable,
    PricingError,
    load_tables,
    select_table,
)

from .conftest import CONFIG


def test_select_pinned_and_effective() -> None:
    tables = load_tables(CONFIG.parent.parent / "config" / "prices")
    pinned = select_table(tables, pin_version="2026-12-01")
    assert pinned.version == "2026-12-01"
    later = select_table(tables, at=date(2027, 7, 1))
    assert later.version == "2027-06-01"
    earlier = select_table(tables, at=date(2026, 12, 15))
    assert earlier.version == "2026-12-01"
    with pytest.raises(PricingError):
        select_table(tables, pin_version="does-not-exist")


def test_cost_is_hand_computable() -> None:
    table = PriceTable(
        version="v1",
        effective_date=date(2026, 1, 1),
        currency="USD",
        models={"m": ModelPrice(input_per_1m=3.0, output_per_1m=15.0)},
    )
    assert table.cost("m", 1_000_000, 0) == 3.0
    assert table.cost("m", 0, 1_000_000) == 15.0
    assert table.cost("m", 2000, 1000) == pytest.approx(0.006 + 0.015)
    with pytest.raises(PricingError):
        table.cost("unknown", 1, 1)


def test_table_hash_is_version_sensitive() -> None:
    a = PriceTable("v1", date(2026, 1, 1), "USD", {"m": ModelPrice(1.0, 2.0)})
    b = PriceTable("v2", date(2026, 1, 1), "USD", {"m": ModelPrice(1.0, 2.0)})
    assert a.sha256() != b.sha256()
    assert a.sha256() == PriceTable("v1", date(2026, 1, 1), "USD", {"m": ModelPrice(1.0, 2.0)}).sha256()

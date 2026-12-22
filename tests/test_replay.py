from __future__ import annotations

import json

from shadowgw.replay import run_replay

from .conftest import CONFIG


def test_small_replay_end_to_end(tmp_path) -> None:
    summary = run_replay(
        CONFIG,
        count=12,
        seed=3,
        output_dir=tmp_path / "artifacts",
        database=tmp_path / "replay.db",
    )
    assert summary["requests"] == 12
    assert summary["reviewed_pairs"] == 12
    assert summary["tool_proposal_records"] > 0
    assert summary["decision"] in {"REPLACE", "DO NOT REPLACE", "INSUFFICIENT EVIDENCE"}
    assert summary["leak_check"]["passed"] is True
    assert summary["leak_check"]["production_requests_contain_canaries"] is True
    assert (tmp_path / "artifacts").exists()
    report_path = tmp_path / "artifacts" / f"{summary['run_id']}.json"
    report = json.loads(report_path.read_text())
    manifest = report["manifest"]
    assert manifest["config_matches_preregistration"] is True
    assert manifest["thresholds_match_preregistration"] is True
    assert manifest["dataset_sha256"]
    assert manifest["price_table_version"]
    assert report["decision"]["decision"] == summary["decision"]
    assert list((tmp_path / "artifacts").glob("*.md"))

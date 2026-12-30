# File guide

[Back to the README](README.md) · 41 tracked paths, grouped by folder. Generated dependencies and local settings are excluded.

## Root

- [`.gitignore`](.gitignore) — Local artifacts excluded from version control
- [`FILES.md`](FILES.md) — Navigation index for the repository
- [`Makefile`](Makefile) — Shortcuts for local workflows
- [`README.md`](README.md) — Project overview, setup and operating notes
- [`pyproject.toml`](pyproject.toml) — Python packaging, dependencies and tool settings

## config

- [`shadow.yaml`](config/shadow.yaml) — Project resource for shadow

## config/prices

- [`2026-12-01.yaml`](config/prices/2026-12-01.yaml) — Project resource for 2026 12 01
- [`2027-06-01.yaml`](config/prices/2027-06-01.yaml) — Project resource for 2027 06 01

## shadowgw

- [`__init__.py`](shadowgw/__init__.py) — Python package entry point for shadowgw
- [`__main__.py`](shadowgw/__main__.py) — Command-line module entry point
- [`cli.py`](shadowgw/cli.py) — Command line entry points.
- [`decision.py`](shadowgw/decision.py) — Pre-registered REPLACE / DO NOT REPLACE / INSUFFICIENT EVIDENCE rules.
- [`gateway.py`](shadowgw/gateway.py) — HTTP gateway and operator API.
- [`metrics.py`](shadowgw/metrics.py) — Metric formulas and report aggregation.
- [`pricing.py`](shadowgw/pricing.py) — Versioned model price tables.
- [`providers.py`](shadowgw/providers.py) — Provider adapters.
- [`redaction.py`](shadowgw/redaction.py) — Fail-closed PII and secret redaction.
- [`replay.py`](shadowgw/replay.py) — Labelled synthetic replay.
- [`report.py`](shadowgw/report.py) — Reproducible decision reports (JSON + Markdown).
- [`review.py`](shadowgw/review.py) — Blind review.
- [`sampling.py`](shadowgw/sampling.py) — Deterministic sampling controls.
- [`settings.py`](shadowgw/settings.py) — Typed configuration loaded from YAML.
- [`shadow.py`](shadowgw/shadow.py) — The shadow path.
- [`storage.py`](shadowgw/storage.py) — SQLite persistence.

## shadowgw/web

- [`app.js`](shadowgw/web/app.js) — Browser interface and event handlers
- [`index.html`](shadowgw/web/index.html) — Main browser entry page
- [`styles.css`](shadowgw/web/styles.css) — Page layout, typography and responsive styles

## tests

- [`__init__.py`](tests/__init__.py) — Python package entry point for tests
- [`conftest.py`](tests/conftest.py) — Conftest · Harness, price_table, base_settings
- [`test_decision.py`](tests/test_decision.py) — Checks decision · base_metrics, test_replace_when_noninferior_cheaper_and_fast_enough, test_do_not_replace_when_candidate_worse
- [`test_gateway.py`](tests/test_gateway.py) — Checks gateway · test_production_response_is_unchanged, test_invalid_request, test_production_failure_returns_502_and_no_shadow
- [`test_metrics.py`](tests/test_metrics.py) — Checks metrics · test_pure_formulas, test_bootstrap_is_seeded_and_contains_mean, test_build_metrics_hand_computed
- [`test_pricing.py`](tests/test_pricing.py) — Checks pricing · test_select_pinned_and_effective, test_cost_is_hand_computable, test_table_hash_is_version_sensitive
- [`test_redaction.py`](tests/test_redaction.py) — Checks redaction · redactor, test_default_patterns, test_private_key_block
- [`test_replay.py`](tests/test_replay.py) — Checks replay · test_small_replay_end_to_end
- [`test_retention.py`](tests/test_retention.py) — Checks retention · test_retention_purges_old_rows_and_keeps_recent
- [`test_review_blind.py`](tests/test_review_blind.py) — Checks review blind · ModelNamingProvider, test_blind_api_hides_identity_everywhere, test_ab_order_is_randomised_and_balanced
- [`test_sampling.py`](tests/test_sampling.py) — Checks sampling · make_storage, test_deterministic_fraction, test_rate_and_task_filters
- [`test_secrets.py`](tests/test_secrets.py) — Checks secrets · EchoProvider, FailingRedactor, test_planted_secrets_never_reach_candidate_database_or_logs
- [`test_shadow_isolation.py`](tests/test_shadow_isolation.py) — Checks shadow isolation · test_candidate_hang_does_not_change_production, test_candidate_down_and_malformed, test_kill_switch_and_budget_and_sampling
- [`test_tool_safety.py`](tests/test_tool_safety.py) — Checks tool safety · SentinelExecutor, ToolCallingProvider, test_candidate_tool_calls_are_recorded_never_executed

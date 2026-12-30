# Shadow Model Gateway

<!-- LIVE_SITE_OVERVIEW:START -->
## Live Demo & Web Showcase

> **Live Site:** [https://tabishsyed777.github.io/shadow-model-gateway/](https://tabishsyed777.github.io/shadow-model-gateway/)  
> *Test tomorrow's AI against today's workload.*

This repository includes a self-contained, zero-build static web showcase published automatically to **GitHub Pages** from [`site/`](site/) via [`.github/workflows/pages.yml`](.github/workflows/pages.yml).

### What's Inside the Live Page
- **Interactive Experience:** Blind A/B review workbench (model names hidden), monthly sampling/cost simulator using pinned `config/prices/2026-12-01.yaml`, and shadow mirroring kill-switch controls.
- **Architecture & Capabilities:** Animated end-to-end SVG pipeline diagram, core engineering guarantees, and intended buyer/user personas.
- **Transparent Readiness & Quickstart:** Clear separation between verified local/benchmark evidence and remaining production milestones, plus copyable CLI setup commands.
- **Production Frontend Standards:** Responsive desktop/tablet/mobile layout, `prefers-reduced-motion` support, light/dark readability, OpenGraph & Twitter Card metadata, canonical URL, inline SVG favicon, `robots.txt`, and optimized portrait loading (`loading="lazy"`, `decoding="async"`).
- **Important Disclosure:** The GitHub Pages site runs entirely client-side as an interactive browser demo backed by real repository artifacts and rule models. Run the Python stack locally (see below) for full backend execution.

### Deployment & Verification
- **Source:** `site/index.html`, `site/assets/tabish-syed.jpg`, `site/robots.txt`, `site/.nojekyll`
- **CI/CD:** `.github/workflows/pages.yml` deploys automatically on pushes to `main` touching `site/**` or the workflow file (`workflow_dispatch` supported).
- **Manual Redeploy:** `gh workflow run pages.yml -R tabishsyed777/shadow-model-gateway --ref main`

### About the Founder
**Tabish Syed** — AI Agent Architect · Founder of Shadow Model Gateway  
- **Phone:** [+91 78750 12501](tel:+917875012501)  
- **Email:** [tabishsyed05@gmail.com](mailto:tabishsyed05@gmail.com?subject=Inquiry%20%E2%80%94%20Shadow%20Model%20Gateway)  
- **LinkedIn:** [linkedin.com/in/tabish-syed-52970325b](https://www.linkedin.com/in/tabish-syed-52970325b/)

---
<!-- LIVE_SITE_OVERVIEW:END -->


[Browse the file guide](FILES.md)

**Try the workflow** — Compare two providers on the same requests while only the primary model answers the caller.

After setup, run `make replay`. Run `make serve` and inspect the dashboard at http://127.0.0.1:8080. The 540 synthetic requests exercise the reporting path. A provider change needs real evaluation data.

An experimental HTTP gateway that keeps serving the production model while
asynchronously mirroring a sampled request to a cheaper candidate model. It
collects tokens, price, latency and retry records, hides model identity during
blind review, and exports a reproducible REPLACE / DO NOT REPLACE /
INSUFFICIENT EVIDENCE decision report.

The candidate is an observer. It has no tool executor, no tool credentials and
no ability to change the production response.

> **Fake-provider results prove the pipeline, not real model quality.** The
> bundled replay uses deterministic offline providers and a simulated judge.
> Point the provider adapters at real models and use human reviewers before
> making an actual replacement decision.

## Safety properties

- **Production first.** The production call is completed and its response is
  returned unchanged before a shadow job is enqueued. Shadow work runs on
  daemon workers behind a bounded queue with timeouts and retries.
- **Fail-closed redaction.** Emails, phones, government IDs, card numbers
  (Luhn-checked), API keys, JWTs, private keys and configured custom patterns
  are removed from nested JSON and tool arguments. If redaction raises, the
  request is not mirrored and the payload is not stored.
- **No tool side effects.** Candidate tool calls are parsed and recorded as
  proposals only. `shadowgw/shadow.py` contains no executor, subprocess or tool
  credentials; tool schemas may be sent to the candidate, but nothing it emits
  can run.
- **Budgeted and switchable.** Sampling rate, task-type filters, hourly cap,
  daily/monthly budget caps and a runtime kill switch all apply to the shadow
  path only.
- **Server-side blindness.** The review API returns only A/B responses, an
  opaque pair id, task type and prompt. No model name, cost, latency, token
  count or underlying call id is returned, and known model names are scrubbed
  from response text and tool arguments.

## Quick start

```bash
cd shadow-model-gateway
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[test]"

pytest                       # 54 tests
python -m shadowgw.cli replay --count 540 --seed 7
python -m shadowgw.cli serve  # http://127.0.0.1:8080
```

The default configuration uses offline fake providers, so everything above
works without network access or API keys.

### Send traffic

```bash
curl -s http://127.0.0.1:8080/v1/chat/completions \
  -H 'content-type: application/json' \
  -d '{
    "messages": [{"role": "user", "content": "Summarise this ticket: refund is late."}],
    "task_type": "summarization",
    "metadata": {"team": "support"}
  }'
```

`task_type`, `run_id` and `metadata` are gateway-only fields; they are stripped
before the request goes to a provider. The production provider's response is
returned byte-for-byte as JSON.

### Review, dashboard and report

- `http://127.0.0.1:8080/` — blind review screen, dashboard with task-type
  filters, decision report with JSON/Markdown export, and an ops tab for the
  kill switch and audit log.
- `GET /api/review/next` and `POST /api/review/{pair_id}` — blind review API.
- `GET /api/dashboard?task_type=qa&run_id=live` — operator metrics.
- `GET /api/decision?run_id=...` and `GET /api/report?format=json|md&run_id=...`
  — decision and export.
- `POST /api/admin/kill-switch` with `{"enabled": false}`.
- CLI: `python -m shadowgw.cli report --run-id <id> --format md`,
  `python -m shadowgw.cli purge`, `python -m shadowgw.cli kill-switch off`.
  Use the global `--database` flag before the subcommand to read a replay
  database: `python -m shadowgw.cli --database data/replay-7-540.db report
  --run-id replay-540-7-2026-12-01 --format md`.

## Architecture

```text
client
  │
  ▼
POST /v1/chat/completions ──► production provider (retries, timeout)
  │                               │
  │                               ▼
  │                        unchanged response
  │
  ├─ store redacted request/production call (SQLite)
  └─ sampling ─► bounded queue ─► shadow worker (daemon threads)
                                   │
                                   ├─ kill switch / budget check
                                   ├─ redact (fail closed)
                                   ├─ candidate provider (timeout, retries)
                                   ├─ record tokens/price/latency/attempts
                                   ├─ record tool proposals only
                                   └─ create blind pair (random A/B order)
                                              │
                                              ▼
                                   blind review API ─► dashboard ─► decision report
```

Storage is SQLite in WAL mode: `requests`, `calls`, `pairs`, `reviews`,
`audit`, and `settings`. Every stored payload passes through the redactor first.

## Configuration

`config/shadow.yaml` controls the gateway. Paths are relative to the project
root.

| Setting | Purpose |
|---|---|
| `production_model`, `candidate_model` | Model ids used for routing and price lookup |
| `providers.*` | `fake` or `openai_compatible` adapters (`base_url`, `api_key_env`) |
| `pricing.table_dir`, `pricing.pin_version` | Versioned price tables; runs pin a version |
| `shadow.timeout_ms`, `max_retries`, `retry_backoff_ms`, `queue_size`, `workers` | Shadow isolation controls |
| `sampling.rate`, `seed`, `max_per_hour`, `include/exclude_task_types` | Deterministic sampling |
| `budget.daily_usd`, `monthly_usd` | Shadow spend caps |
| `retention_days` | Purge horizon for requests, calls, pairs and reviews |
| `review.reviewer_cost_per_review`, `judge_cost_per_answer` | Costs reported separately from model spend |
| `decision.*` | Thresholds fixed before a run and hashed into the report |
| `redaction.custom_patterns` | Named regexes (for example `ACME-...`, `TICKET-...`) |

Price tables live in `config/prices/<effective-date>.yaml` and include input
and output USD per 1M tokens. The selected table's version and SHA-256 are in
every report.

## Metric definitions

- **Cost per accepted answer** = all spend for a model on the evaluated set,
  including failed calls and retries, divided by the number of answers marked
  acceptable. Undefined when accepted answers = 0 (`null`, with an explicit
  note in the report).
- **Disagreement rate** = pairs marked materially different / reviewed pairs.
- **Slow tail** = p95 latency (nearest rank) and the mean of the slowest 5%.
  Timeouts are included and censored at the configured timeout.
- **Paired comparison** = candidate acceptability − production acceptability
  per reviewed pair, with a percentile bootstrap confidence interval (seeded).
- **Reviewer/judge cost** is shown separately from model spend.

Decision rules are pre-registered in `decision`:

- Fewer than `min_reviewed_pairs`, or too few reviewed pairs for a required task
  type → **INSUFFICIENT EVIDENCE**.
- Disagreement above `max_disagreement_rate`, candidate failure rate above
  `max_candidate_failure_rate`, quality CI entirely below zero, cost ratio above
  `max_cost_ratio`, or p95 latency ratio above `max_p95_latency_ratio` →
  **DO NOT REPLACE**.
- Quality CI lower bound at or above `-noninferiority_margin`, cost ratio and
  latency ratio within limits → **REPLACE**.
- Otherwise → **INSUFFICIENT EVIDENCE**.

## Replay result (540 synthetic requests)

Command: `python -m shadowgw.cli replay --count 540 --seed 7`
Run id: `replay-540-7-2026-12-01` (price table `2026-12-01`).

| | Production | Candidate |
|---|---:|---:|
| Calls | 540 | 540 |
| Failures / timeouts | 0 / 0 | 0 / 0 |
| Spend (USD) | 0.283395 | 0.028448 |
| Accepted answers | 438 | 474 |
| Cost per accepted answer (USD) | 0.000647 | 0.000060 |
| p95 latency (ms, measured) | 15.86 | 13.42 |
| Mean slowest 5% (ms, measured) | 24.52 | 18.97 |

- Reviewed pairs: 540 across qa (116), summarization (109), extraction (93),
  tool_use (101), adversarial_pii (121).
- Disagreement rate: 82 / 540 = **15.19%**.
- Mean paired acceptability delta: **+0.0667**, 95% bootstrap CI
  **[+0.0222, +0.1074]** (2000 samples, seed 11); wins/ties/losses = 87/402/51.
- Judge cost: **$2.16**, reported separately from model spend.
- Decision: **REPLACE** (all fixed-threshold checks pass).
- Leak check: 726 planted canaries; none appear in candidate requests, the
  database or captured logs, while the production provider did receive them.
- Tool proposals recorded: 101; none executed.

Latency values vary between runs because they are measured; accepted answers,
spend, disagreement, the delta and its CI are reproducible from the same seed.
The manifest stores the dataset hash, config hash, threshold hash, price table
version/hash and seed.

## Tests

| Contract item | Test |
|---|---|
| Planted secrets never in candidate requests, database, logs | `tests/test_secrets.py` |
| No candidate output can trigger a tool side effect | `tests/test_tool_safety.py` |
| Candidate down/hanging/malformed leaves production unchanged; added latency budget | `tests/test_shadow_isolation.py` |
| Blind API leaks no model identity through fields, IDs or ordering | `tests/test_review_blind.py` |
| Metric formulas match hand-computed fixtures, including zero accepted answers | `tests/test_metrics.py` |
| Decision rules and threshold hashing | `tests/test_decision.py` |
| Redaction, nested JSON, fail-closed behavior | `tests/test_redaction.py` |
| Versioned pricing | `tests/test_pricing.py` |
| Sampling controls | `tests/test_sampling.py` |
| Retention purge | `tests/test_retention.py` |
| End-to-end small replay | `tests/test_replay.py` |
| Gateway response passthrough, reports, dashboard, kill switch API | `tests/test_gateway.py` |

The hanging-candidate test states a **100 ms added-latency budget** and compares
median request latency against a shadow-disabled baseline.

## Reproducing a decision

1. Pin the price table version in `config/shadow.yaml`.
2. Fix the decision thresholds before collecting reviews.
3. Run the replay or collect live traffic with a fixed sampling seed.
4. Review pairs blindly (human reviewers, or the simulated judge for pipeline
   testing only).
5. Export `GET /api/report?format=json&run_id=<run>` or
   `python -m shadowgw.cli report --run-id <run> --format md`.

The report contains the config/threshold hashes, dataset hash and seed, price
table version/hash, per-model metrics, per-task metrics, the paired bootstrap
CI and the decision with its check-by-check reasons.

## Limitations

- The bundled replay uses fake providers and a simulated judge. It validates
  plumbing, redaction, isolation and formulas, not model quality.
- Regex redaction is defense in depth, not a guarantee. Custom patterns handle
  organization-specific identifiers; false positives and negatives are possible.
- The server has no authentication and binds localhost by default. Do not expose
  it directly to the internet.
- SQLite and in-process workers suit a single-node evaluation deployment; a
  multi-node deployment needs shared storage and a real job queue.
- A hung candidate provider call is abandoned on a daemon thread at the timeout.
  The provider's own timeout should also be set.
- No trace exporter is configured. The audit table is the trace surface, and the
  leak test scans the database (including audit) and captured logs.
- Retention purging is a CLI operation (`python -m shadowgw.cli purge`).

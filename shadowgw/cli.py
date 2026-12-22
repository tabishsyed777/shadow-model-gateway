"""Command line entry points."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .pricing import load_tables, select_table
from .providers import build_provider
from .redaction import Redactor
from .report import build_report, render_markdown
from .settings import load_settings
from .shadow import ShadowService
from .storage import Storage


def _components(config: str, database: str | None = None):
    settings = load_settings(config)
    if database:
        settings = replace(settings, database=database)
    storage = Storage(settings.database_path)
    storage.init()
    price_table = select_table(
        load_tables(settings.pricing_dir), pin_version=settings.pricing.pin_version
    )
    return settings, storage, price_table


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .gateway import create_app

    settings, storage, price_table = _components(args.config, args.database)
    production_settings = settings.providers.get("production") or settings.providers.get("default")
    candidate_settings = settings.providers.get("candidate") or settings.providers.get("default")
    if production_settings is None or candidate_settings is None:
        raise SystemExit("providers.production and providers.candidate must be configured")
    production = build_provider(production_settings)
    candidate = build_provider(candidate_settings)
    shadow = ShadowService(settings, storage, candidate, price_table).start()
    app = create_app(
        settings=settings,
        storage=storage,
        production_provider=production,
        candidate_provider=candidate,
        price_table=price_table,
        shadow_service=shadow,
        redactor=Redactor.from_settings(settings.redaction),
    )
    try:
        uvicorn.run(app, host=args.host, port=args.port)
    finally:
        shadow.stop()
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    from .replay import run_replay

    summary = run_replay(
        args.config,
        count=args.count,
        seed=args.seed,
        output_dir=args.output_dir,
        database=args.database,
        verify_leaks=not args.skip_leak_check,
    )
    print(json.dumps(summary, indent=2, sort_keys=True))
    if args.count < 500:
        print("warning: the contract asks for at least 500 replay requests", file=sys.stderr)
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    settings, storage, price_table = _components(args.config, args.database)
    report = build_report(storage, settings, price_table, args.run_id, task_type=args.task_type)
    text = (
        render_markdown(report)
        if args.format == "md"
        else json.dumps(report, indent=2, sort_keys=True)
    )
    if args.out:
        Path(args.out).write_text(text)
    else:
        print(text)
    return 0


def cmd_purge(args: argparse.Namespace) -> int:
    settings, storage, _ = _components(args.config, args.database)
    cutoff = (
        datetime.now(timezone.utc) - timedelta(days=settings.retention_days)
    ).isoformat(timespec="milliseconds")
    counts = storage.purge_before(cutoff)
    storage.audit("retention_purge", {"cutoff": cutoff, **counts})
    print(json.dumps({"cutoff": cutoff, "deleted": counts}, indent=2, sort_keys=True))
    return 0


def cmd_kill_switch(args: argparse.Namespace) -> int:
    _, storage, _ = _components(args.config, args.database)
    enabled = args.state == "on"
    storage.set_setting("shadow_enabled", enabled)
    storage.audit("kill_switch", {"enabled": enabled, "source": "cli"})
    print(json.dumps({"shadow_enabled": enabled}))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="shadowgw", description="Shadow Model Gateway")
    parser.add_argument("--config", default="config/shadow.yaml")
    parser.add_argument(
        "--database",
        default=None,
        help="override the database path (for example a replay database)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the gateway and dashboard")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8080)
    serve.set_defaults(func=cmd_serve)

    replay = sub.add_parser("replay", help="replay labelled synthetic traffic")
    replay.add_argument("--count", type=int, default=540)
    replay.add_argument("--seed", type=int, default=7)
    replay.add_argument("--output-dir", default=None)
    replay.add_argument("--database", default=None)
    replay.add_argument("--skip-leak-check", action="store_true")
    replay.set_defaults(func=cmd_replay)

    report = sub.add_parser("report", help="export a decision report")
    report.add_argument("--run-id", required=True)
    report.add_argument("--format", choices=["json", "md"], default="md")
    report.add_argument("--task-type", default=None)
    report.add_argument("--out", default=None)
    report.set_defaults(func=cmd_report)

    purge = sub.add_parser("purge", help="delete data older than the retention period")
    purge.set_defaults(func=cmd_purge)

    kill = sub.add_parser("kill-switch", help="turn shadow traffic on or off")
    kill.add_argument("state", choices=["on", "off"])
    kill.set_defaults(func=cmd_kill_switch)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

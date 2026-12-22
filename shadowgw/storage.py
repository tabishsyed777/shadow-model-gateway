"""SQLite persistence.

Only redacted payloads are ever written here.  Each operation uses its own
short-lived connection (WAL mode) so background shadow workers and request
threads do not share connection state.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    task_type TEXT NOT NULL,
    request_json TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    sampling_decision TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS calls (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    role TEXT NOT NULL,
    model TEXT NOT NULL,
    ts TEXT NOT NULL,
    status TEXT NOT NULL,
    latency_ms REAL NOT NULL DEFAULT 0,
    timed_out INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 1,
    price_table_version TEXT,
    input_price_per_1m REAL,
    output_price_per_1m REAL,
    response_json TEXT,
    tool_proposals_json TEXT,
    error TEXT
);
CREATE TABLE IF NOT EXISTS pairs (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    production_call_id TEXT NOT NULL,
    candidate_call_id TEXT NOT NULL,
    a_call_id TEXT NOT NULL,
    b_call_id TEXT NOT NULL,
    task_type TEXT NOT NULL,
    created_at TEXT NOT NULL,
    order_key TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reviews (
    id TEXT PRIMARY KEY,
    pair_id TEXT NOT NULL UNIQUE,
    reviewer TEXT NOT NULL,
    reviewer_kind TEXT NOT NULL DEFAULT 'human',
    a_acceptable INTEGER NOT NULL,
    b_acceptable INTEGER NOT NULL,
    same_or_different TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    detail_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_calls_run_role ON calls(run_id, role);
CREATE INDEX IF NOT EXISTS idx_calls_ts ON calls(ts);
CREATE INDEX IF NOT EXISTS idx_requests_run ON requests(run_id);
CREATE INDEX IF NOT EXISTS idx_pairs_run ON pairs(run_id);
"""


class Storage:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.path), timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=10000")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init(self) -> None:
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)

    # ---- requests -----------------------------------------------------
    def insert_request(
        self,
        *,
        request_id: str,
        run_id: str,
        task_type: str,
        request: dict[str, Any],
        metadata: dict[str, Any],
        sampling_decision: str,
        ts: str | None = None,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO requests(id, run_id, ts, task_type, request_json, metadata_json, sampling_decision)"
                " VALUES (?,?,?,?,?,?,?)",
                (
                    request_id,
                    run_id,
                    ts or utcnow(),
                    task_type,
                    json.dumps(request, sort_keys=True, default=str),
                    json.dumps(metadata, sort_keys=True, default=str),
                    sampling_decision,
                ),
            )

    def get_request(self, request_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM requests WHERE id=?", (request_id,)).fetchone()
        return dict(row) if row else None

    def list_requests(self, run_id: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM requests WHERE run_id=? ORDER BY ts, id", (run_id,)
            ).fetchall()
        return [dict(row) for row in rows]

    def count_sampled_since(self, since_iso: str) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM requests WHERE sampling_decision='sampled' AND ts>=?",
                (since_iso,),
            ).fetchone()
        return int(row["n"])

    # ---- calls --------------------------------------------------------
    def insert_call(self, call: dict[str, Any]) -> None:
        fields = [
            "id",
            "request_id",
            "run_id",
            "role",
            "model",
            "ts",
            "status",
            "latency_ms",
            "timed_out",
            "prompt_tokens",
            "completion_tokens",
            "cost_usd",
            "attempts",
            "price_table_version",
            "input_price_per_1m",
            "output_price_per_1m",
            "response_json",
            "tool_proposals_json",
            "error",
        ]
        defaults = {
            "ts": utcnow(),
            "status": "ok",
            "latency_ms": 0.0,
            "timed_out": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cost_usd": 0.0,
            "attempts": 1,
        }
        values = []
        for name in fields:
            value = call.get(name, defaults.get(name))
            if name in {"response_json", "tool_proposals_json"} and value is not None:
                value = json.dumps(value, sort_keys=True, default=str)
            values.append(value)
        with self.connect() as conn:
            conn.execute(
                f"INSERT INTO calls({','.join(fields)}) VALUES ({','.join('?' for _ in fields)})",
                values,
            )

    def get_call(self, call_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM calls WHERE id=?", (call_id,)).fetchone()
        return dict(row) if row else None

    def list_calls(
        self,
        run_id: str | None = None,
        *,
        role: str | None = None,
        model: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses, params = [], []
        if run_id is not None:
            clauses.append("run_id=?")
            params.append(run_id)
        if role is not None:
            clauses.append("role=?")
            params.append(role)
        if model is not None:
            clauses.append("model=?")
            params.append(model)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM calls{where} ORDER BY ts, id", params
            ).fetchall()
        return [dict(row) for row in rows]

    def spend_since(self, since_iso: str, role: str = "candidate") -> float:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(cost_usd),0) AS spend FROM calls WHERE role=? AND ts>=?",
                (role, since_iso),
            ).fetchone()
        return float(row["spend"])

    # ---- pairs --------------------------------------------------------
    def create_pair(self, pair: dict[str, Any]) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO pairs(id, run_id, request_id, production_call_id, candidate_call_id,"
                " a_call_id, b_call_id, task_type, created_at, order_key)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    pair["id"],
                    pair["run_id"],
                    pair["request_id"],
                    pair["production_call_id"],
                    pair["candidate_call_id"],
                    pair["a_call_id"],
                    pair["b_call_id"],
                    pair["task_type"],
                    pair.get("created_at") or utcnow(),
                    pair["order_key"],
                ),
            )

    def get_pair(self, pair_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM pairs WHERE id=?", (pair_id,)).fetchone()
        return dict(row) if row else None

    def list_pairs(self, run_id: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if run_id is None:
                rows = conn.execute("SELECT * FROM pairs ORDER BY created_at, id").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM pairs WHERE run_id=? ORDER BY created_at, id", (run_id,)
                ).fetchall()
        return [dict(row) for row in rows]

    def next_unreviewed_pair(self) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT p.* FROM pairs p LEFT JOIN reviews r ON r.pair_id=p.id"
                " WHERE r.id IS NULL ORDER BY p.created_at, p.id LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def reviewed_pairs(self, run_id: str | None = None) -> list[dict[str, Any]]:
        sql = (
            "SELECT p.*, r.id AS review_id, r.reviewer, r.reviewer_kind, r.a_acceptable,"
            " r.b_acceptable, r.same_or_different, r.reason, r.created_at AS reviewed_at"
            " FROM pairs p JOIN reviews r ON r.pair_id=p.id"
        )
        params: list[Any] = []
        if run_id is not None:
            sql += " WHERE p.run_id=?"
            params.append(run_id)
        sql += " ORDER BY p.created_at, p.id"
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    # ---- reviews ------------------------------------------------------
    def insert_review(self, review: dict[str, Any]) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO reviews(id, pair_id, reviewer, reviewer_kind, a_acceptable,"
                " b_acceptable, same_or_different, reason, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    review["id"],
                    review["pair_id"],
                    review["reviewer"],
                    review.get("reviewer_kind", "human"),
                    int(bool(review["a_acceptable"])),
                    int(bool(review["b_acceptable"])),
                    review["same_or_different"],
                    review["reason"],
                    review.get("created_at") or utcnow(),
                ),
            )

    def review_for_pair(self, pair_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM reviews WHERE pair_id=?", (pair_id,)).fetchone()
        return dict(row) if row else None

    # ---- settings / audit --------------------------------------------
    def set_setting(self, key: str, value: Any) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO settings(key,value) VALUES(?,?)"
                " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value)),
            )

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def audit(self, kind: str, detail: dict[str, Any] | None = None) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO audit(ts, kind, detail_json) VALUES (?,?,?)",
                (utcnow(), kind, json.dumps(detail or {}, sort_keys=True, default=str)),
            )

    def list_audit(self, limit: int = 200) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]

    # ---- retention ----------------------------------------------------
    def purge_before(self, cutoff_iso: str) -> dict[str, int]:
        counts: dict[str, int] = {}
        with self.connect() as conn:
            pair_ids = [
                row["id"]
                for row in conn.execute(
                    "SELECT id FROM pairs WHERE created_at < ?", (cutoff_iso,)
                ).fetchall()
            ]
            if pair_ids:
                marks = ",".join("?" for _ in pair_ids)
                counts["reviews"] = conn.execute(
                    f"DELETE FROM reviews WHERE pair_id IN ({marks})", pair_ids
                ).rowcount
            counts["pairs"] = conn.execute(
                "DELETE FROM pairs WHERE created_at < ?", (cutoff_iso,)
            ).rowcount
            counts["calls"] = conn.execute(
                "DELETE FROM calls WHERE ts < ?", (cutoff_iso,)
            ).rowcount
            counts["requests"] = conn.execute(
                "DELETE FROM requests WHERE ts < ?", (cutoff_iso,)
            ).rowcount
        return counts

    # ---- test / diagnostics ------------------------------------------
    def dump_text(self) -> str:
        """Every text value in the database, for leak assertions."""
        chunks: list[str] = []
        with self.connect() as conn:
            tables = [
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            ]
            for table in tables:
                for row in conn.execute(f"SELECT * FROM {table}").fetchall():
                    for value in row:
                        if value is not None:
                            chunks.append(str(value))
        return "\n".join(chunks)

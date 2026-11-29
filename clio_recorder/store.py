"""Where the record lives: two PostgreSQL tables, and the only code that writes to them.

`runs` has one row per question. `events` has one row per step. Each event carries a hash of itself and
of the event before it (aegis_guard.audit), and the run remembers its last hash, so an edited, removed
or reordered step shows up the next time the run is read.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from aegis_contracts import Event, Run
from aegis_guard import audit
from aegis_guard.redact import redact, redact_text
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id        text PRIMARY KEY,
    tenant    text NOT NULL,
    asked_by  text NOT NULL,
    question  text NOT NULL,
    status    text NOT NULL,
    started   timestamptz NOT NULL,
    finished  timestamptz,
    answer    text NOT NULL DEFAULT '',
    last_seq  integer NOT NULL,
    last_hash text NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_by_tenant ON runs (tenant, started DESC);
CREATE TABLE IF NOT EXISTS events (
    run_id text NOT NULL REFERENCES runs (id),
    seq    integer NOT NULL,
    time   timestamptz NOT NULL,
    tenant text NOT NULL,
    actor  text NOT NULL,
    kind   text NOT NULL,
    text   text NOT NULL,
    data   text NOT NULL,  -- the exact JSON text that was hashed, so the hash can always be worked out again
    hash   text NOT NULL,
    PRIMARY KEY (run_id, seq)
);
"""
_SCHEMA_LOCK = 0x636C696F  # "clio": two copies starting together take turns creating the tables

STATUS_AFTER = {"asked": "running", "approval_wanted": "waiting_for_a_person", "answer": "done", "error": "failed"}
FINISHED = ("done", "refused", "failed")


class Conflict(Exception):
    """The event does not fit the record: no such run, a finished run, another tenant's run, a second start."""


def _plain(text: str) -> str:
    # PostgreSQL text cannot hold a NUL character, and a secret has no business in the record.
    return redact_text(text.replace("\x00", ""))


def _entry(run_id: str, seq: int, time: datetime, tenant: str, actor: str, kind: str, text: str, data: str) -> dict:
    """What is hashed for one event. Built the same way when writing and when checking."""
    when = time.astimezone(UTC).isoformat()
    return {
        "run_id": run_id,
        "seq": seq,
        "time": when,
        "tenant": tenant,
        "actor": actor,
        "kind": kind,
        "text": text,
        "data": data,
    }


class Store:
    def __init__(self, database_url: str = "") -> None:
        """An empty address means the standard PostgreSQL settings in the environment (PGHOST, PGUSER, ...)."""
        # Always talk UTF-8, whatever the database was created with, so text comes back as text.
        settings = {"row_factory": dict_row, "client_encoding": "utf8"}
        self.pool = ConnectionPool(database_url, min_size=1, max_size=10, kwargs=settings, open=True)
        with self.pool.connection() as db:
            db.execute("SELECT pg_advisory_xact_lock(%s)", (_SCHEMA_LOCK,))
            db.execute(SCHEMA)

    def close(self) -> None:
        self.pool.close()

    def ready(self) -> bool:
        with self.pool.connection() as db:
            return db.execute("SELECT 1 AS ok").fetchone()["ok"] == 1

    def append(self, event: Event) -> Event:
        """Add one step to a run and return it as stored. The recorder, not the sender, sets the order and the time."""
        now = datetime.now(UTC)
        actor, text = _plain(event.actor)[:200], _plain(event.text)
        data = json.dumps(redact(event.data), sort_keys=True, separators=(",", ":"))
        with self.pool.connection() as db:  # one transaction: it commits when the block ends, or not at all
            if event.kind == "asked":
                started = db.execute(
                    "INSERT INTO runs (id, tenant, asked_by, question, status, started, last_seq, last_hash)"
                    " VALUES (%s, %s, %s, %s, 'running', %s, 0, %s) ON CONFLICT (id) DO NOTHING RETURNING id",
                    (event.run_id, event.tenant, actor, text[:4000], now, audit.FIRST),  # the whole question is in the step
                ).fetchone()
                if started is None:
                    raise Conflict("a run with this id already exists")
            # FOR UPDATE makes two steps of the same run wait for each other, so the order has no gaps or repeats.
            run = db.execute("SELECT * FROM runs WHERE id = %s FOR UPDATE", (event.run_id,)).fetchone()
            if run is None:
                raise Conflict("no such run. The first step of a run must be 'asked'")
            if run["tenant"] != event.tenant:
                raise Conflict("this run belongs to another tenant")
            if run["status"] in FINISHED:
                raise Conflict(f"this run is {run['status']}. A finished run takes no more steps")

            seq = run["last_seq"] + 1
            entry = _entry(event.run_id, seq, now, event.tenant, actor, event.kind, text, data)
            link = audit.link(run["last_hash"], entry)
            db.execute(
                "INSERT INTO events (run_id, seq, time, tenant, actor, kind, text, data, hash)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (event.run_id, seq, now, event.tenant, actor, event.kind, text, data, link),
            )
            if event.kind == "decision":
                status = "running" if event.data.get("go") is True else "refused"
            else:
                status = STATUS_AFTER.get(event.kind, run["status"])
            db.execute(
                "UPDATE runs SET last_seq = %s, last_hash = %s, status = %s, finished = %s, answer = %s WHERE id = %s",
                (seq, link, status, now if status in FINISHED else None, text if event.kind == "answer" else "", event.run_id),
            )
        return Event(run_id=event.run_id, seq=seq, time=now, tenant=event.tenant, actor=actor, kind=event.kind, text=text,
                     data=json.loads(data))  # fmt: skip

    def runs(self, tenant: str, limit: int = 50, before: datetime | None = None) -> list[Run]:
        """A tenant's runs, newest first. `before` pages back through older ones."""
        with self.pool.connection() as db:
            rows = db.execute(
                "SELECT * FROM runs WHERE tenant = %s AND (%s::timestamptz IS NULL OR started < %s)"
                " ORDER BY started DESC, id LIMIT %s",
                (tenant, before, before, limit),
            ).fetchall()
        return [Run.model_validate(row) for row in rows]

    def run(self, tenant: str, run_id: str) -> tuple[Run, list[Event], bool] | None:
        """One run with every step, and whether the record is intact. None when the tenant has no such run."""
        with self.pool.connection() as db:
            run = db.execute("SELECT * FROM runs WHERE id = %s AND tenant = %s", (run_id, tenant)).fetchone()
            if run is None:
                return None
            rows = db.execute("SELECT * FROM events WHERE run_id = %s ORDER BY seq", (run_id,)).fetchall()
        hashed = [
            (_entry(r["run_id"], r["seq"], r["time"], r["tenant"], r["actor"], r["kind"], r["text"], r["data"]), r["hash"])
            for r in rows
        ]
        # Every link must hold, and the run must end where it remembers ending: that catches steps cut off the end.
        ends_right = bool(rows) and rows[-1]["seq"] == run["last_seq"] == len(rows) and rows[-1]["hash"] == run["last_hash"]
        intact = audit.first_broken(hashed) is None and ends_right
        events = [Event.model_validate(row | {"data": json.loads(row["data"])}) for row in rows]
        return Run.model_validate(run), events, intact

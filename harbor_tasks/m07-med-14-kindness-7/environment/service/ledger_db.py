"""Transactional SQLite repository for the m07-med-14-kindness-7 shuttle dispatch ledger."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

SERVICE_DIR = Path(__file__).resolve().parent
SEED_PATH = SERVICE_DIR / "seed.json"

TABLE_SPECS: tuple[tuple[str, str], ...] = (
    ("meta", "k TEXT PRIMARY KEY, v TEXT NOT NULL"),
    ("limits", "desk TEXT PRIMARY KEY, amount INTEGER NOT NULL CHECK (amount >= 0), ord INTEGER NOT NULL UNIQUE"),
    (
        "jobs",
        "key TEXT PRIMARY KEY, desk TEXT NOT NULL REFERENCES limits(desk), "
        "local_no INTEGER NOT NULL CHECK (local_no > 0), need INTEGER NOT NULL CHECK (need > 0), "
        "unit INTEGER NOT NULL CHECK (unit > 0), priority INTEGER NOT NULL, ord INTEGER NOT NULL UNIQUE",
    ),
    (
        "source_pages",
        "round INTEGER NOT NULL CHECK (round IN (0, 1)), page INTEGER NOT NULL CHECK (page >= 0), "
        "pos INTEGER NOT NULL CHECK (pos BETWEEN 0 AND 7), key TEXT NOT NULL REFERENCES jobs(key), "
        "source TEXT NOT NULL CHECK (source IN ('A', 'B')), version INTEGER NOT NULL CHECK (version >= 0), "
        "attempt INTEGER NOT NULL CHECK (attempt >= 0), row_id TEXT NOT NULL, "
        "status TEXT NOT NULL CHECK (status IN ('OK', 'SCOPE_DENIED')), "
        "value INTEGER CHECK (value IS NULL OR value >= 0), PRIMARY KEY (round, page, pos)",
    ),
    (
        "desk_wait",
        "desk TEXT PRIMARY KEY REFERENCES limits(desk), pending_polls INTEGER NOT NULL CHECK (pending_polls >= 0), "
        "ord INTEGER NOT NULL UNIQUE",
    ),
    (
        "desk_lag",
        "desk TEXT NOT NULL REFERENCES limits(desk), key TEXT NOT NULL REFERENCES jobs(key), "
        "ord INTEGER NOT NULL, PRIMARY KEY (desk, key)",
    ),
    (
        "latest_sources",
        "key TEXT NOT NULL REFERENCES jobs(key), source TEXT NOT NULL CHECK (source IN ('A', 'B')), "
        "version INTEGER NOT NULL CHECK (version >= 0), attempt INTEGER NOT NULL CHECK (attempt >= 0), "
        "row_id TEXT NOT NULL, status TEXT NOT NULL CHECK (status IN ('OK', 'SCOPE_DENIED')), "
        "value INTEGER CHECK (value IS NULL OR value >= 0), PRIMARY KEY (key, source)",
    ),
    (
        "baseline_sources",
        "key TEXT NOT NULL REFERENCES jobs(key), source TEXT NOT NULL CHECK (source IN ('A', 'B')), "
        "version INTEGER NOT NULL CHECK (version >= 0), attempt INTEGER NOT NULL CHECK (attempt >= 0), "
        "row_id TEXT NOT NULL, status TEXT NOT NULL CHECK (status IN ('OK', 'SCOPE_DENIED')), "
        "value INTEGER CHECK (value IS NULL OR value >= 0), PRIMARY KEY (key, source)",
    ),
    ("drafts", "id TEXT PRIMARY KEY, lines TEXT NOT NULL, seq INTEGER NOT NULL UNIQUE"),
    (
        "runs",
        "run_id TEXT PRIMARY KEY, draft_id TEXT NOT NULL REFERENCES drafts(id), "
        "lines TEXT NOT NULL, seq INTEGER NOT NULL UNIQUE",
    ),
    ("desk_polls", "desk TEXT PRIMARY KEY REFERENCES limits(desk), count INTEGER NOT NULL DEFAULT 0 CHECK (count >= 0)"),
    (
        "receipts",
        "id INTEGER PRIMARY KEY, owner_desk TEXT NOT NULL REFERENCES limits(desk), ord REAL NOT NULL, "
        "desk TEXT NOT NULL, run_id TEXT NOT NULL, step INTEGER NOT NULL, "
        "state TEXT NOT NULL CHECK (state = 'DONE'), ticket TEXT NOT NULL UNIQUE, lines TEXT, seq INTEGER NOT NULL",
    ),
    ("acks", "desk TEXT PRIMARY KEY REFERENCES limits(desk), ack TEXT NOT NULL UNIQUE, seq INTEGER NOT NULL UNIQUE"),
    (
        "filings",
        "id INTEGER PRIMARY KEY CHECK (id = 1), run_id TEXT NOT NULL, acks TEXT NOT NULL, "
        "delta TEXT NOT NULL, summary TEXT NOT NULL, archive TEXT NOT NULL UNIQUE, seq INTEGER NOT NULL UNIQUE",
    ),
    (
        "service_state",
        "id INTEGER PRIMARY KEY CHECK (id = 1), seq INTEGER NOT NULL, seen TEXT NOT NULL, "
        "wave INTEGER NOT NULL DEFAULT 0, page INTEGER NOT NULL DEFAULT 0, cursor TEXT, seal TEXT, "
        "draft_id TEXT, run_id TEXT, closed INTEGER NOT NULL DEFAULT 0 CHECK (closed IN (0, 1)), repair_desk TEXT",
    ),
    ("journal", "seq INTEGER PRIMARY KEY, trace TEXT NOT NULL, events TEXT NOT NULL"),
)

IMMUTABLE_GUARDS: tuple[tuple[str, str, str], ...] = (
    ("limits", "limits", "immutable policy"),
    ("jobs", "jobs", "immutable policy"),
    ("source_pages", "source_pages", "immutable source feed"),
    ("desk_wait", "desk_wait", "immutable policy"),
    ("desk_lag", "desk_lag", "immutable policy"),
    ("baseline_sources", "baseline", "draft baseline is locked"),
    ("drafts", "drafts", "saved draft is locked"),
    ("runs", "runs", "queued run is locked"),
    ("receipts", "receipts", "desk receipt is locked"),
    ("acks", "acks", "desk ack is locked"),
    ("filings", "filings", "final filing is locked"),
    ("journal", "journal", "call journal is locked"),
)


@dataclass
class ServiceStateRecord:
    seq: int
    seen: set[str]
    wave: int
    page: int
    cursor: str | None
    seal: str | None
    draft_id: str | None
    run_id: str | None
    closed: bool
    repair: str | None


def db_path() -> Path:
    explicit = os.getenv("HOP_DATA")
    if explicit:
        return Path(explicit) / "ledger.db"
    base = Path(os.getenv("HOP_LOG") or os.getenv("HOP_LOG_DIR") or "hop-logs")
    return base / "data" / "ledger.db"


class ShuttleLedgerStore:
    """Manages SQLite lifecycle, immutable triggers, seeding, and typed queries."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    @classmethod
    def open(cls) -> ShuttleLedgerStore:
        path = db_path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        is_new = not path.exists()
        conn = sqlite3.connect(path, isolation_level=None, timeout=10)
        conn.execute("PRAGMA foreign_keys = ON")
        if is_new:
            os.chmod(path, 0o600)
        store = cls(conn)
        store._ensure_initialized()
        return store

    def close(self) -> None:
        self.conn.close()

    def _ensure_initialized(self) -> None:
        exists = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='service_state'"
        ).fetchone()
        if exists is None:
            for table, cols in TABLE_SPECS:
                self.conn.execute(f"CREATE TABLE IF NOT EXISTS {table} ({cols})")
            for table, prefix, msg in IMMUTABLE_GUARDS:
                for op in ("UPDATE", "DELETE"):
                    trig = f"{prefix}_immutable_{op.lower()}"
                    self.conn.execute(
                        f"CREATE TRIGGER IF NOT EXISTS {trig} "
                        f"BEFORE {op} ON {table} BEGIN SELECT RAISE(ABORT, '{msg}'); END"
                    )
        seeded = self.conn.execute("SELECT v FROM meta WHERE k='seeded'").fetchone()
        if seeded is None:
            with self.transaction():
                self._populate_seed()
                self.conn.executemany(
                    "INSERT INTO meta(k, v) VALUES (?, ?)",
                    [("seeded", "1"), ("schema", "1")],
                )

    def _populate_seed(self) -> None:
        seed = json.loads(SEED_PATH.read_text(encoding="utf-8"))
        self.conn.execute("INSERT INTO meta(k, v) VALUES (?, ?)", ("domain", seed["domain"]))
        self.conn.executemany(
            "INSERT INTO limits(desk, amount, ord) VALUES (?, ?, ?)",
            [(x["desk"], x["amount"], x["ord"]) for x in seed["limits"]],
        )
        self.conn.executemany(
            "INSERT INTO jobs(key, desk, local_no, need, unit, priority, ord) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(x["key"], x["desk"], x["local_no"], x["need"], x["unit"], x["priority"], x["ord"]) for x in seed["jobs"]],
        )
        self.conn.executemany(
            "INSERT INTO source_pages(round, page, pos, key, source, version, attempt, row_id, status, value) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (x["round"], x["page"], x["pos"], x["key"], x["source"],
                 x["version"], x["attempt"], x["row_id"], x["status"], x["value"])
                for x in seed["source_pages"]
            ],
        )
        self.conn.executemany(
            "INSERT INTO desk_wait(desk, pending_polls, ord) VALUES (?, ?, ?)",
            [(x["desk"], x["pending_polls"], x["ord"]) for x in seed["desk_wait"]],
        )
        self.conn.executemany(
            "INSERT INTO desk_polls(desk, count) VALUES (?, 0)",
            [(x["desk"],) for x in seed["desk_wait"]],
        )
        self.conn.executemany(
            "INSERT INTO desk_lag(desk, key, ord) VALUES (?, ?, ?)",
            [(x["desk"], x["key"], x["ord"]) for x in seed["desk_lag"]],
        )
        self.conn.execute(
            "INSERT INTO service_state(id, seq, seen, wave, page, cursor, seal, draft_id, "
            "run_id, closed, repair_desk) VALUES (1, 0, '[]', 0, 0, 'FIRST', NULL, NULL, NULL, 0, NULL)"
        )

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.conn.execute("COMMIT")
        except Exception:
            try:
                self.conn.execute("ROLLBACK")
            except Exception:
                pass
            raise

    def load_state(self) -> ServiceStateRecord:
        row = self.conn.execute(
            "SELECT seq, seen, wave, page, cursor, seal, draft_id, run_id, closed, repair_desk "
            "FROM service_state WHERE id = 1"
        ).fetchone()
        return ServiceStateRecord(
            seq=row[0],
            seen=set(json.loads(row[1])),
            wave=row[2],
            page=row[3],
            cursor=row[4],
            seal=row[5],
            draft_id=row[6],
            run_id=row[7],
            closed=bool(row[8]),
            repair=row[9],
        )

    def save_state(self, st: ServiceStateRecord) -> None:
        self.conn.execute(
            "UPDATE service_state SET seq = ?, seen = ?, wave = ?, page = ?, cursor = ?, "
            "seal = ?, draft_id = ?, run_id = ?, closed = ?, repair_desk = ? WHERE id = 1",
            (
                st.seq,
                json.dumps(sorted(st.seen)),
                st.wave,
                st.page,
                st.cursor,
                st.seal,
                st.draft_id,
                st.run_id,
                int(st.closed),
                st.repair,
            ),
        )

    def jobs(self) -> dict[str, dict[str, int]]:
        return {
            key: {"need": need, "unit": unit, "priority": priority}
            for key, need, unit, priority in self.conn.execute(
                "SELECT key, need, unit, priority FROM jobs ORDER BY ord"
            )
        }

    def limits(self) -> dict[str, int]:
        return dict(self.conn.execute("SELECT desk, amount FROM limits ORDER BY ord"))

    def sources(self, table: str = "latest_sources") -> dict[tuple[str, str], dict[str, Any]]:
        return {
            (key, src): {"version": ver, "attempt": att, "id": rid, "status": status, "value": val}
            for key, src, ver, att, rid, status, val in self.conn.execute(
                f"SELECT key, source, version, attempt, row_id, status, value FROM {table}"
            )
        }

    def draft_lines(self, draft_id: str) -> dict[str, list[Any]]:
        raw = self.conn.execute("SELECT lines FROM drafts WHERE id = ?", (draft_id,)).fetchone()[0]
        return json.loads(raw)

    def run_lines(self, run_id: str) -> dict[str, list[Any]]:
        raw = self.conn.execute("SELECT lines FROM runs WHERE run_id = ?", (run_id,)).fetchone()[0]
        return json.loads(raw)

    def receipts_for(self, owner: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        rows = self.conn.execute(
            "SELECT desk, run_id, step, state, ticket, lines FROM receipts "
            "WHERE owner_desk = ? ORDER BY ord",
            (owner,),
        )
        for desk, run_id, step, state, ticket, lines in rows:
            entry: dict[str, Any] = {
                "run": run_id,
                "desk": desk,
                "step": step,
                "state": state,
                "ticket": ticket,
            }
            if lines is not None:
                entry["lines"] = json.loads(lines)
            items.append(entry)
        return items

    def record_journal(self, seq: int, trace: dict[str, Any], events: list[dict[str, Any]]) -> None:
        self.conn.execute(
            "INSERT INTO journal(seq, trace, events) VALUES (?, ?, ?)",
            (seq, json.dumps(trace), json.dumps(events)),
        )


def connect() -> sqlite3.Connection:
    return ShuttleLedgerStore.open().conn

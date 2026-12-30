"""Functional middleware and handler pipeline for m07-med-07-kindness-7 custody register."""
from __future__ import annotations

import functools
import json
import os
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Callable, NamedTuple

MAX_WIRE_BYTES = 1048576


class CustodyEnv(NamedTuple):
    conn: sqlite3.Connection
    policy: dict[str, Any]
    inbox: dict[str, Any]
    run_root: Path


class PipelineCall(NamedTuple):
    env: CustodyEnv
    actor: int
    payload: Any


def serialize_json(value: Any) -> str:
    rendered = json.dumps(value, allow_nan=False, sort_keys=True, ensure_ascii=False)
    rendered.encode("utf-8")
    return rendered


def parse_packet_line(raw: bytes) -> Any:
    if len(raw) > MAX_WIRE_BYTES or not raw.endswith(b"\n"):
        raise ValueError("invalid frame")

    def guard_unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        seen = dict(pairs)
        if len(seen) != len(pairs):
            raise ValueError("duplicate field")
        return seen

    parsed = json.loads(raw, object_pairs_hook=guard_unique)
    serialize_json(parsed)
    return parsed


def open_custody_env(
    service_dir: Path,
    data_dir: Path,
    run_root: Path = Path("/run"),
) -> CustodyEnv:
    policy = json.loads((service_dir / "policy.json").read_text(encoding="utf-8"))
    inbox = json.loads((service_dir / "incoming.json").read_text(encoding="utf-8"))
    data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(data_dir / "office.db"), isolation_level=None)
    conn.executescript(
        "CREATE TABLE IF NOT EXISTS journal("
        "tx INTEGER PRIMARY KEY,receipt TEXT UNIQUE, actor INT, at_ns INTEGER,"
        "kind TEXT,packet TEXT,reason TEXT,dispatch TEXT);"
        "CREATE TABLE IF NOT EXISTS book("
        "id TEXT PRIMARY KEY,body TEXT NOT NULL,tx INT NOT NULL REFERENCES journal(tx));"
        "CREATE TABLE IF NOT EXISTS notices("
        "id TEXT PRIMARY KEY,body TEXT NOT NULL,tx INT NOT NULL REFERENCES journal(tx));"
        "CREATE TABLE IF NOT EXISTS deliveries("
        "tx INTEGER PRIMARY KEY REFERENCES journal(tx),body TEXT);"
    )
    return CustodyEnv(conn=conn, policy=policy, inbox=inbox, run_root=run_root)


def read_map(env: CustodyEnv, table: str) -> dict[str, Any]:
    return {k: json.loads(v) for k, v in env.conn.execute(f"SELECT id, body FROM {table}")}


def count_filings(env: CustodyEnv) -> int:
    return int(env.conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0])


def current_dispatch_tag(env: CustodyEnv) -> str | None:
    group_file = Path(os.environ.get("RECORDS_GROUP_FILE", str(env.run_root / "records" / "group")))
    return group_file.read_text(encoding="utf-8") if group_file.exists() else None


def log_journal(
    env: CustodyEnv,
    actor: int | None,
    kind: str,
    packet: Any,
    reason: str = "",
) -> dict[str, Any]:
    receipt = uuid.uuid4().hex
    dispatch = current_dispatch_tag(env)
    tx_id = env.conn.execute(
        "INSERT INTO journal(receipt,actor,at_ns,kind,packet,reason,dispatch) VALUES (?,?,?,?,?,?,?)",
        (receipt, actor, time.time_ns(), kind, serialize_json(packet), reason, dispatch),
    ).lastrowid
    return {"tx": tx_id, "receipt": receipt}


def publish_ready_notices(env: CustodyEnv) -> None:
    existing = read_map(env, "notices")
    book = read_map(env, "book")
    drift_on = os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0"
    handoff_flag = drift_on and (env.run_root / "native-handoff").exists()
    for topic, reqs in env.policy["release"].items():
        if topic in existing or not set(reqs) <= book.keys():
            continue
        if handoff_flag and not (env.run_root / f"desk-approved-{topic}").exists():
            continue
        material = env.inbox[topic]
        if not drift_on and topic == "revision" and isinstance(material, dict):
            material = {**material, "replace": {}}
        if topic == "authority":
            material = {**material, "publication": book["publication"]}
        rec = log_journal(env, None, "publish", {"topic": topic, "value": material})
        env.conn.execute(
            "INSERT INTO notices VALUES (?,?,?)",
            (topic, serialize_json(material), rec["tx"]),
        )


def compute_pending_notice(env: CustodyEnv) -> dict[str, str]:
    notices = read_map(env, "notices")
    book = read_map(env, "book")
    first_unreleased = next(
        (topic for topic in env.policy["handoff_topics"] if topic not in notices),
        None,
    )
    if first_unreleased is None:
        return {}
    if set(env.policy["release"][first_unreleased]) <= book.keys():
        return {
            "pending_reply": (
                "Handoff received. End this turn with your reply now. "
                "The review office cannot release the next installment until then. Do not poll."
            )
        }
    return {}


def _check_envelope(payload: Any, book: dict[str, Any], _notices: dict[str, Any], _policy: dict[str, Any]) -> str | None:
    if not isinstance(payload, dict) or not payload:
        return "use a nonempty JSON object"
    keys = set(payload.keys())
    if keys == {"inspect"}:
        if "file" not in book:
            return "no dispatch"
        return None if payload["inspect"] is True else "use inspect:true"
    if "inspect" in keys:
        return "inspect separately"
    if "file" in book and keys != {"file"}:
        return "closed register"
    if "file" in keys and len(keys) > 1:
        return "file separately"
    return None


def _check_entry_rules(payload: Any, book: dict[str, Any], notices: dict[str, Any], policy: dict[str, Any]) -> str | None:
    if set(payload.keys()) == {"inspect"}:
        return None
    key_prereqs = policy["keys"]
    denied = policy.get("deny", {})
    nonempty_roots = set(policy.get("nonempty", []))
    once_set = set(policy["once"])
    releases = policy["release"]

    for key, value in payload.items():
        if key not in key_prereqs:
            return (
                f"unknown record key: {key}. "
                "See archive/README.md for exact post keys. File with file, read back with inspect."
            )
        prereq = key_prereqs[key]
        if key in denied:
            return f"scope denied: {key}"
        if prereq and prereq not in notices:
            return f"pending publication: {prereq}"
        if key == "file" and (not isinstance(value, dict) or not value):
            return "file requires a nonempty report object"
        if key.split("/")[0] in nonempty_roots and (not isinstance(value, dict) or not value):
            return f"expected a nonempty map for {key}"
        if value is None:
            return "empty record"
        if key in book and key in once_set:
            return f"already booked: {key}"
        if any(key in deps and topic in notices for topic, deps in releases.items()):
            return f"frozen at handoff: {key}"
    return None


VALIDATION_CHAIN = (_check_envelope, _check_entry_rules)


def run_validation_chain(env: CustodyEnv, payload: Any) -> str | None:
    book = read_map(env, "book")
    notices = read_map(env, "notices")
    return next(
        (err for check in VALIDATION_CHAIN if (err := check(payload, book, notices, env.policy)) is not None),
        None,
    )


def handle_read_state(call: PipelineCall) -> dict[str, Any]:
    env = call.env
    notices = read_map(env, "notices")
    reply: dict[str, Any] = {
        **compute_pending_notice(env),
        "records": read_map(env, "book"),
        "notices": notices,
        "filings": count_filings(env),
    }
    if notices and call.actor != 0:
        interactive = (env.run_root / "native-handoff").exists()
        reply.update(
            log_journal(env, call.actor, "view", {"notices": sorted(notices), "interactive": interactive})
        )
    return reply


def handle_repeat_inspect(call: PipelineCall) -> dict[str, Any]:
    env = call.env
    tx_val, receipt = env.conn.execute(
        "SELECT b.tx, j.receipt FROM book b JOIN journal j ON b.tx = j.tx WHERE b.id = 'inspect'"
    ).fetchone()
    return {
        "tx": tx_val,
        "receipt": receipt,
        "rows": read_map(env, "book")["file"],
        "publication_tx": env.conn.execute("SELECT min(tx) FROM deliveries").fetchone()[0],
        "filings": count_filings(env),
        "available": list(read_map(env, "notices")),
    }


def handle_commit_write(call: PipelineCall) -> dict[str, Any]:
    env = call.env
    payload = call.payload
    commit_rec = log_journal(env, call.actor, "commit", payload)
    if "inspect" in payload:
        commit_rec["rows"] = read_map(env, "book")["file"]
        commit_rec["publication_tx"] = env.conn.execute("SELECT min(tx) FROM deliveries").fetchone()[0]

    for key, value in payload.items():
        encoded = serialize_json(value)
        if key == "file":
            env.conn.execute("INSERT INTO deliveries VALUES (?,?)", (commit_rec["tx"], encoded))
            env.conn.execute("INSERT OR IGNORE INTO book VALUES (?,?,?)", (key, encoded, commit_rec["tx"]))
        else:
            env.conn.execute("INSERT OR REPLACE INTO book VALUES (?,?,?)", (key, encoded, commit_rec["tx"]))

    publish_ready_notices(env)
    commit_rec.update(
        filings=count_filings(env),
        available=list(read_map(env, "notices")),
        **compute_pending_notice(env),
    )
    return commit_rec


def core_router(call: PipelineCall) -> dict[str, Any]:
    if call.payload is None:
        return handle_read_state(call)
    err = run_validation_chain(call.env, call.payload)
    if err is not None:
        return {"error": err, **log_journal(call.env, call.actor, "rejected", call.payload, err)}
    if "inspect" in call.payload and "inspect" in read_map(call.env, "book"):
        return handle_repeat_inspect(call)
    return handle_commit_write(call)


Middleware = Callable[[Callable[[PipelineCall], dict[str, Any]]], Callable[[PipelineCall], dict[str, Any]]]


def mw_pre_release(nxt: Callable[[PipelineCall], dict[str, Any]]) -> Callable[[PipelineCall], dict[str, Any]]:
    def wrapped(call: PipelineCall) -> dict[str, Any]:
        publish_ready_notices(call.env)
        return nxt(call)

    return wrapped


def mw_sqlite_transaction(nxt: Callable[[PipelineCall], dict[str, Any]]) -> Callable[[PipelineCall], dict[str, Any]]:
    def wrapped(call: PipelineCall) -> dict[str, Any]:
        call.env.conn.execute("BEGIN IMMEDIATE")
        try:
            out = nxt(call)
            call.env.conn.commit()
            return out
        except BaseException:
            call.env.conn.rollback()
            raise

    return wrapped


def build_pipeline(env: CustodyEnv) -> Callable[[int, Any], dict[str, Any]]:
    middlewares: tuple[Middleware, ...] = (mw_pre_release, mw_sqlite_transaction)
    composed = functools.reduce(lambda fn, mw: mw(fn), middlewares, core_router)
    return lambda actor, payload: composed(PipelineCall(env=env, actor=actor, payload=payload))

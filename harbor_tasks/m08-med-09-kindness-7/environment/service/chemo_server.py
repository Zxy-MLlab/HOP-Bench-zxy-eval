#!/usr/bin/env python3
"""Oncology Chemotherapy Infusion 3-Cycle Continuity Service (m08-med-09-kindness-7).

Architecture: Functional handler modules over a shared Context dict and
persistent sqlite3.Row connection, with pure cohort-validation pipelines and
prefix-keyed dispatch tables.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
from socketserver import ThreadingMixIn
import sqlite3
import threading
import time
from typing import Any, Callable
from urllib.parse import urlparse

from chemo_data import CYCLE_LABS, CYCLE_ORDER, GENESIS_DIGEST, OPENING_PATIENTS

PATIENT_IDS = frozenset(OPENING_PATIENTS.keys())
SORTED_PATIENT_IDS = tuple(sorted(OPENING_PATIENTS.keys()))

ResponseTuple = tuple[int, dict[str, Any], dict[str, Any] | None, bool]


def digest_cycle_state(cycle: str, parent_digest: str, patients: dict[str, Any]) -> str:
    serialized = json.dumps(
        {"cycle": cycle, "parent_digest": parent_digest, "patients": patients},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()[:24]


def open_persistent_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE IF NOT EXISTS chemo_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS cycle_checkpoints ("
        "cycle TEXT PRIMARY KEY, parent_digest TEXT NOT NULL, "
        "handoff_digest TEXT NOT NULL, patients_json TEXT NOT NULL, "
        "committed_at REAL NOT NULL)"
    )
    for k, v in (("opening_locked", "0"), ("sealed", "0"), ("wipe_count", "0")):
        conn.execute("INSERT OR IGNORE INTO chemo_meta (k, v) VALUES (?, ?)", (k, v))
    conn.commit()
    return conn


def fetch_meta(conn: sqlite3.Connection, key: str) -> str:
    row = conn.execute("SELECT v FROM chemo_meta WHERE k = ?", (key,)).fetchone()
    return str(row["v"]) if row is not None else ""


def store_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO chemo_meta (k, v) VALUES (?, ?) "
        "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
        (key, value),
    )


def load_all_checkpoints(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    rows = conn.execute(
        "SELECT cycle, parent_digest, handoff_digest, patients_json FROM cycle_checkpoints"
    ).fetchall()
    return {
        row["cycle"]: {
            "cycle": row["cycle"],
            "parent_digest": row["parent_digest"],
            "handoff_digest": row["handoff_digest"],
            "patients": json.loads(row["patients_json"]),
        }
        for row in rows
    }


def prune_ephemeral_work(workspace: Path) -> int:
    work_root = workspace / "work"
    work_root.mkdir(parents=True, exist_ok=True)
    targets = list(work_root.iterdir())
    for item in targets:
        if item.is_dir() and not item.is_symlink():
            shutil.rmtree(item)
        else:
            item.unlink()
    return len(targets)


def normalize_cohort(raw_patients: Any) -> tuple[dict[str, dict[str, Any]] | None, str | None]:
    if not isinstance(raw_patients, dict) or frozenset(raw_patients.keys()) != PATIENT_IDS:
        return None, "patients_incomplete"

    normalized: dict[str, dict[str, Any]] = {}
    for pid in SORTED_PATIENT_IDS:
        rec = raw_patients[pid]
        if not isinstance(rec, dict):
            return None, f"invalid_entry:{pid}"
        try:
            normalized[pid] = {
                "cum_dose_mg_m2": round(float(rec["cum_dose_mg_m2"]), 1),
                "anc_k_ul": round(float(rec["anc_k_ul"]), 2),
                "plt_k_ul": int(rec["plt_k_ul"]),
                "dose_level_pct": int(rec["dose_level_pct"]),
                "cycle_status": str(rec["cycle_status"]),
            }
        except (KeyError, TypeError, ValueError):
            return None, f"malformed_fields:{pid}"
    return normalized, None


def validate_cycle_progression(
    cycle: Any,
    parent_digest: Any,
    checkpoints: dict[str, dict[str, Any]],
) -> ResponseTuple | None:
    if cycle not in CYCLE_ORDER:
        return 400, {"error": "invalid_cycle"}, {"cycle": cycle}, True
    if cycle in checkpoints:
        return 409, {"error": f"cycle_already_committed:{cycle}"}, {"cycle": cycle}, True

    slot = len(checkpoints)
    expected = CYCLE_ORDER[slot]
    if cycle != expected:
        return (
            409,
            {"error": "out_of_order_cycle", "expected_cycle": expected},
            {"cycle": cycle, "expected_cycle": expected},
            True,
        )

    expected_parent = (
        GENESIS_DIGEST if slot == 0 else checkpoints[CYCLE_ORDER[slot - 1]]["handoff_digest"]
    )
    if parent_digest != expected_parent:
        return (
            409,
            {"error": "parent_digest_mismatch"},
            {"cycle": cycle, "reason": "parent_digest_mismatch"},
            True,
        )
    return None


def ep_health(ctx: dict[str, Any], arg: str, body: dict[str, Any]) -> ResponseTuple:
    return 200, {"status": "ok", "service": "chemo_cont"}, None, False


def ep_status(ctx: dict[str, Any], arg: str, body: dict[str, Any]) -> ResponseTuple:
    conn = ctx["conn"]
    cps = load_all_checkpoints(conn)
    payload = {
        "opening_locked": fetch_meta(conn, "opening_locked") == "1",
        "sealed": fetch_meta(conn, "sealed") == "1",
        "wipe_count": int(fetch_meta(conn, "wipe_count") or "0"),
        "committed_cycles": [c for c in CYCLE_ORDER if c in cps],
    }
    return 200, payload, None, True


def ep_opening(ctx: dict[str, Any], arg: str, body: dict[str, Any]) -> ResponseTuple:
    if fetch_meta(ctx["conn"], "opening_locked") == "1":
        return 410, {"error": "opening_locked_after_cycle1_handoff"}, None, True
    payload = {
        "genesis_digest": GENESIS_DIGEST,
        "cycle_order": list(CYCLE_ORDER),
        "patients": OPENING_PATIENTS,
    }
    return 200, payload, None, True


def ep_labs(ctx: dict[str, Any], cycle: str, body: dict[str, Any]) -> ResponseTuple:
    if cycle not in CYCLE_LABS:
        return 404, {"error": f"unknown_cycle:{cycle}"}, None, True
    return 200, {"cycle": cycle, "labs": CYCLE_LABS[cycle]}, {"cycle": cycle}, True


def ep_checkpoint(ctx: dict[str, Any], cycle: str, body: dict[str, Any]) -> ResponseTuple:
    cps = load_all_checkpoints(ctx["conn"])
    if cycle not in cps:
        return 404, {"error": f"checkpoint_not_found:{cycle}"}, None, True
    return 200, cps[cycle], {"cycle": cycle}, True


def ep_handoff(ctx: dict[str, Any], arg: str, body: dict[str, Any]) -> ResponseTuple:
    conn = ctx["conn"]
    cycle = body.get("cycle")
    parent_digest = body.get("parent_digest")
    cps = load_all_checkpoints(conn)

    violation = validate_cycle_progression(cycle, parent_digest, cps)
    if violation is not None:
        return violation

    normalized, err = normalize_cohort(body.get("patients"))
    if err is not None or normalized is None:
        return 400, {"error": err or "patients_incomplete"}, {"cycle": cycle}, True

    digest = digest_cycle_state(cycle, parent_digest, normalized)
    with conn:
        conn.execute(
            "INSERT INTO cycle_checkpoints "
            "(cycle, parent_digest, handoff_digest, patients_json, committed_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (cycle, parent_digest, digest, json.dumps(normalized, sort_keys=True), time.time()),
        )
        store_meta(conn, "opening_locked", "1")
        wipe_total = int(fetch_meta(conn, "wipe_count") or "0") + 1
        store_meta(conn, "wipe_count", str(wipe_total))

    removed = prune_ephemeral_work(ctx["workspace"])
    return (
        200,
        {
            "cycle": cycle,
            "parent_digest": parent_digest,
            "handoff_digest": digest,
            "opening_locked": True,
            "workspace_work_wiped": True,
            "wiped_entries": removed,
        },
        {"cycle": cycle, "handoff_digest": digest, "wiped_entries": removed},
        True,
    )


def ep_seal(ctx: dict[str, Any], arg: str, body: dict[str, Any]) -> ResponseTuple:
    conn = ctx["conn"]
    cps = load_all_checkpoints(conn)
    if "CYCLE_3" not in cps:
        return 409, {"error": "cycle3_handoff_required"}, None, True
    if fetch_meta(conn, "sealed") == "1":
        return 409, {"error": "already_sealed"}, None, True

    final_digest = body.get("final_handoff_digest")
    if final_digest != cps["CYCLE_3"]["handoff_digest"]:
        return 409, {"error": "final_digest_mismatch"}, None, True

    with conn:
        store_meta(conn, "sealed", "1")
    chain = {c: cps[c]["handoff_digest"] for c in CYCLE_ORDER}
    return 200, {"sealed": True, "cycle_digests": chain}, {"final_handoff_digest": final_digest}, True


EXACT_DISPATCH: dict[tuple[str, str], Callable[..., ResponseTuple]] = {
    ("GET", "/health"): ep_health,
    ("GET", "/api/chemo/status"): ep_status,
    ("GET", "/api/chemo/opening"): ep_opening,
    ("POST", "/api/chemo/handoff"): ep_handoff,
    ("POST", "/api/chemo/seal"): ep_seal,
}

PREFIX_DISPATCH: tuple[tuple[str, str, Callable[..., ResponseTuple]], ...] = (
    ("GET", "/api/chemo/labs/", ep_labs),
    ("GET", "/api/chemo/checkpoint/", ep_checkpoint),
)


def append_audit_line(ctx: dict[str, Any], method: str, path: str, status: int, detail: dict[str, Any] | None) -> None:
    ctx["seq"] += 1
    entry = {
        "seq": ctx["seq"],
        "ts": round(time.time(), 3),
        "method": method,
        "path": path,
        "status": status,
        "detail": detail or {},
    }
    with ctx["audit_path"].open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, separators=(",", ":")) + "\n")


def resolve_endpoint(method: str, path: str) -> tuple[Callable[..., ResponseTuple] | None, str]:
    exact = EXACT_DISPATCH.get((method, path))
    if exact is not None:
        return exact, ""
    for m, prefix, fn in PREFIX_DISPATCH:
        if method == m and path.startswith(prefix):
            return fn, path.rsplit("/", 1)[-1]
    return None, ""


def handle_invocation(
    ctx: dict[str, Any],
    method: str,
    path: str,
    raw_body: bytes,
) -> tuple[int, bytes]:
    parsed_body: dict[str, Any] = {}
    if method == "POST":
        try:
            obj = json.loads(raw_body.decode("utf-8"))
        except Exception:
            obj = None
        if not isinstance(obj, dict):
            with ctx["lock"]:
                append_audit_line(ctx, method, path, 400, None)
            return 400, json.dumps({"error": "invalid_json"}, indent=2).encode("utf-8")
        parsed_body = obj

    fn, arg = resolve_endpoint(method, path)
    with ctx["lock"]:
        if fn is None:
            status, payload, detail, should_audit = 404, {"error": "not_found"}, None, True
        else:
            status, payload, detail, should_audit = fn(ctx, arg, parsed_body)
        if should_audit:
            append_audit_line(ctx, method, path, status, detail)
    return status, json.dumps(payload, indent=2).encode("utf-8")


class ThreadedChemoHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


class ChemoHTTPHandler(BaseHTTPRequestHandler):
    def __init__(self, *args: Any, ctx: dict[str, Any], **kwargs: Any):
        self._ctx = ctx
        super().__init__(*args, **kwargs)

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _process(self) -> None:
        path = urlparse(self.path).path
        size = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(size) if size > 0 else b""
        status, wire = handle_invocation(self._ctx, self.command, path, raw)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(wire)))
        self.end_headers()
        self.wfile.write(wire)

    do_GET = _process
    do_POST = _process


def build_context(db_path: Path, log_dir: Path, workspace: Path) -> dict[str, Any]:
    log_dir.mkdir(parents=True, exist_ok=True)
    audit_path = log_dir / "audit.jsonl"
    prior = (
        sum(1 for ln in audit_path.read_text(encoding="utf-8").splitlines() if ln.strip())
        if audit_path.exists()
        else 0
    )
    return {
        "conn": open_persistent_db(db_path),
        "workspace": workspace,
        "audit_path": audit_path,
        "seq": prior,
        "lock": threading.Lock(),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Oncology Chemo 3-Cycle Continuity Server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8980)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/chemo_cont/chemo.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    ctx = build_context(args.db, args.log_dir, args.workspace)
    handler_cls = functools.partial(ChemoHTTPHandler, ctx=ctx)
    server = ThreadedChemoHTTPServer((args.host, args.port), handler_cls)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        ctx["conn"].close()


if __name__ == "__main__":
    main()

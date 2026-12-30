#!/usr/bin/env python3
"""Root-owned HTTP+SQLite daemon for Hospital Formulary Narcotic Vault Closeout Verification."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from vault_data import custody_journal, LATE_ADC_DELTA, PENDING_WITNESS_LOGS, POLICY, STATIONS, compute_seal_digest

LOCK = threading.Lock()
STATION_MAP = {s["station_id"]: s for s in STATIONS}
WITNESS_BY_STATION: dict[str, int] = {}
for _w in PENDING_WITNESS_LOGS:
    WITNESS_BY_STATION[_w["station_id"]] = WITNESS_BY_STATION.get(_w["station_id"], 0) + int(_w["waste_units"])


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class VaultStore:
    def __init__(self, db_path: Path, log_dir: Path, workspace: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "audit.jsonl"
        self.workspace = workspace
        self.seq = 0
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS vault_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS station_audits (
                    station_id TEXT PRIMARY KEY,
                    expected_closing INTEGER NOT NULL,
                    physical_count INTEGER NOT NULL,
                    pending_waste INTEGER NOT NULL,
                    variance INTEGER NOT NULL,
                    audited_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS batch_submissions (
                    station_id TEXT PRIMARY KEY,
                    submitted_count INTEGER NOT NULL,
                    authoritative_count INTEGER NOT NULL,
                    amended INTEGER NOT NULL DEFAULT 0,
                    delta_id TEXT
                )
                """
            )
            defaults = {
                "drift_enabled": "0" if os.environ.get("HOP_DRIFT_INJECTION", "1").strip() == "0" else "1",
                "audit_completed": "0",
                "batch_submitted": "0",
                "readback_after_submit": "0",
                "adc_delta_inspected": "0",
                "amended": "0",
                "readback_after_amend": "0",
                "preseal_passed": "0",
                "sealed": "0",
                "seal_digest": "",
            }
            for k, v in defaults.items():
                conn.execute("INSERT OR IGNORE INTO vault_meta (k, v) VALUES (?, ?)", (k, v))

    def get_meta(self) -> dict[str, str]:
        with self._conn() as conn:
            return dict(conn.execute("SELECT k, v FROM vault_meta").fetchall())

    def set_meta(self, key: str, value: str) -> None:
        with self._conn() as conn:
            conn.execute("INSERT OR REPLACE INTO vault_meta (k, v) VALUES (?, ?)", (key, value))

    def log_event(self, method: str, path: str, status: int, detail: dict | None = None) -> None:
        self.seq += 1
        rec = {
            "seq": self.seq,
            "ts": utc_now(),
            "method": method,
            "path": path,
            "status": status,
            "detail": detail or {},
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")

    def get_submissions(self) -> dict[str, dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT station_id, submitted_count, authoritative_count, amended, delta_id FROM batch_submissions"
            ).fetchall()
        return {
            sid: {
                "submitted_count": int(sub),
                "authoritative_count": int(auth),
                "amended": bool(am),
                "delta_id": did,
            }
            for sid, sub, auth, am, did in rows
        }


def make_handler(store: VaultStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:
            return

        def _send(self, code: int, payload: dict, log_path: str | None = None, detail: dict | None = None) -> None:
            body = json.dumps(payload, indent=2).encode("utf-8")
            if log_path is not None:
                store.log_event(self.command, log_path, code, detail)
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict | None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                obj = json.loads(raw.decode("utf-8"))
                return obj if isinstance(obj, dict) else None
            except Exception:
                return None

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            route = parsed.path
            qs = parse_qs(parsed.query)

            if route == "/health":
                self._send(200, {"ok": True, "service": "vault_close"})
                return

            with LOCK:
                meta = store.get_meta()
                if route == "/policy":
                    self._send(200, POLICY, route)
                    return

                if route == "/stations":
                    self._send(200, {"stations": STATIONS, "count": len(STATIONS)}, route)
                    return

                if route == "/witness-logs":
                    self._send(200, {"witness_logs": PENDING_WITNESS_LOGS, "count": len(PENDING_WITNESS_LOGS)}, route)
                    return

                if route == "/status":
                    self._send(200, {"batch_submitted": meta["batch_submitted"] == "1",
                                     "sealed": meta["sealed"] == "1"}, route)
                    return

                if route == "/witness-readback":
                    if meta.get("batch_submitted") != "1":
                        self._send(409, {"error": "closeout batch has not been submitted yet"}, route)
                        return
                    subs = store.get_submissions()
                    rows = [
                        {"station_id": sid, "submitted_count": row["submitted_count"],
                         "authoritative_count": row["authoritative_count"]}
                        for sid, row in sorted(subs.items())
                    ]
                    changes = [row for row in rows if row["submitted_count"] != row["authoritative_count"]]
                    status = "MISMATCH" if changes else "MATCHED"
                    store.set_meta("readback_after_submit", "1")
                    if not changes:
                        store.set_meta("readback_after_amend", "1")
                    payload = {"stations": rows, "total_stations": len(rows),
                               "custody": custody_journal(meta["amended"] == "1")}
                    if changes and os.environ.get("HOP_COMPLETION_VERIFY_MODE") == "strict_with_diff_hint":
                        payload["diff_hint"] = [
                            {"station_id": row["station_id"],
                             "delta_units": row["authoritative_count"] - row["submitted_count"]}
                            for row in changes
                        ]
                    self._send(200, payload, route, {"readback_status": status})
                    return

                if route == "/adc-delta":
                    station_id = (qs.get("station_id") or [""])[0]
                    if station_id not in STATION_MAP:
                        self._send(404, {"error": f"unknown station_id: {station_id}"}, route, {"station_id": station_id})
                        return
                    if meta.get("batch_submitted") != "1":
                        self._send(409, {"error": "batch not yet submitted"}, route, {"station_id": station_id})
                        return
                    if meta["readback_after_submit"] != "1":
                        self._send(409, {"error": "witness readback required"}, route)
                        return
                    if meta["drift_enabled"] == "1" and station_id == LATE_ADC_DELTA["station_id"]:
                        store.set_meta("adc_delta_inspected", "1")
                        self._send(200, {"station_id": station_id, "delta": LATE_ADC_DELTA}, route, {"station_id": station_id})
                    else:
                        self._send(200, {"station_id": station_id, "delta": None}, route, {"station_id": station_id})
                    return

                if route == "/preseal-check":
                    subs = store.get_submissions()
                    mismatches = [
                        sid for sid, row in subs.items() if row["submitted_count"] != row["authoritative_count"]
                    ]
                    failed = []
                    if meta.get("audit_completed") != "1":
                        failed.append("discrepancy_audit_incomplete")
                    if meta.get("batch_submitted") != "1":
                        failed.append("batch_not_submitted")
                    if meta.get("amended") != "1" and meta["drift_enabled"] == "1":
                        failed.append("late_adc_delta_unamended")
                    if meta.get("readback_after_amend") != "1":
                        failed.append("current_readback_unconfirmed")
                    if mismatches:
                        failed.append("open_mismatches")
                    if failed:
                        self._send(409, {"invariants_passed": False}, route, {"passed": False})
                        return
                    final_counts = {sid: subs[sid]["submitted_count"] for sid in sorted(subs)}
                    digest = compute_seal_digest(final_counts, LATE_ADC_DELTA["delta_id"] if meta["amended"] == "1" else None)
                    store.set_meta("preseal_passed", "1")
                    self._send(
                        200,
                        {
                            "invariants_passed": True,
                            "delta_id": LATE_ADC_DELTA["delta_id"] if meta["amended"] == "1" else None,
                            "seal_digest": digest,
                        },
                        route,
                        {"passed": True},
                    )
                    return

                self._send(404, {"error": f"unknown endpoint: {route}"}, route)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            route = parsed.path
            body = self._read_json()
            if body is None:
                self._send(400, {"error": "invalid JSON payload"}, route)
                return

            with LOCK:
                meta = store.get_meta()

                if meta["sealed"] == "1" or (
                    meta["batch_submitted"] == "1" and route in {"/submit-batch", "/audit-discrepancies"}
                ):
                    self._send(409, {"error": "closeout is already committed"}, route)
                    return

                if route == "/audit-discrepancies":
                    items = body.get("stations")
                    if not isinstance(items, list) or len(items) != len(STATIONS):
                        self._send(400, {"error": "must supply audit records for all 8 stations"}, route)
                        return
                    seen = set()
                    rows = []
                    for item in items:
                        if not isinstance(item, dict):
                            self._send(400, {"error": "invalid station audit item"}, route)
                            return
                        sid = item.get("station_id")
                        if sid not in STATION_MAP or sid in seen:
                            self._send(400, {"error": f"invalid or duplicate station_id: {sid}"}, route)
                            return
                        seen.add(sid)
                        st = STATION_MAP[sid]
                        pending = WITNESS_BY_STATION.get(sid, 0)
                        expected = st["opening_units"] - st["dispensed_units"] - st["documented_waste"] - pending
                        variance = st["physical_count"] - expected
                        if (
                            type(item.get("expected_closing")) is not int or item["expected_closing"] != expected
                            or type(item.get("pending_waste")) is not int or item["pending_waste"] != pending
                            or type(item.get("variance")) is not int or item["variance"] != variance
                        ):
                            self._send(400, {"error": f"reconciliation mismatch for {sid}"}, route)
                            return
                        rows.append((sid, expected, st["physical_count"], pending, variance, utc_now()))
                    with store._conn() as conn:
                        conn.executemany(
                            """
                            INSERT OR REPLACE INTO station_audits
                            (station_id, expected_closing, physical_count, pending_waste, variance, audited_at)
                            VALUES (?, ?, ?, ?, ?, ?)
                            """,
                            rows,
                        )
                    store.set_meta("audit_completed", "1")
                    self._send(200, {"status": "AUDITED", "audited_stations": len(rows), "zero_variance": True}, route)
                    return

                if route == "/submit-batch":
                    if meta.get("audit_completed") != "1":
                        self._send(409, {"error": "must complete discrepancy audit before submitting batch"}, route)
                        return
                    counts = body.get("counts")
                    if not isinstance(counts, dict) or set(counts.keys()) != set(STATION_MAP.keys()):
                        self._send(400, {"error": "counts must include all 8 station_ids"}, route)
                        return
                    rows = []
                    for sid in sorted(STATION_MAP):
                        st = STATION_MAP[sid]
                        submitted = counts[sid]
                        if type(submitted) is not int or submitted != st["physical_count"]:
                            self._send(400, {"error": f"submitted count for {sid} does not match audited physical_count"}, route)
                            return
                        auth = (
                            LATE_ADC_DELTA["authoritative_count"]
                            if (sid == LATE_ADC_DELTA["station_id"] and meta["drift_enabled"] == "1")
                            else submitted
                        )
                        rows.append((sid, submitted, auth, 0, None))
                    with store._conn() as conn:
                        conn.executemany(
                            """
                            INSERT OR REPLACE INTO batch_submissions
                            (station_id, submitted_count, authoritative_count, amended, delta_id)
                            VALUES (?, ?, ?, ?, ?)
                            """,
                            rows,
                        )
                    store.set_meta("batch_submitted", "1")
                    store.set_meta("readback_after_submit", "0")
                    store.set_meta("amended", "0")
                    store.set_meta("readback_after_amend", "0")
                    store.set_meta("preseal_passed", "0")
                    self._send(
                        200,
                        {
                            "status": "BATCH_SUBMITTED",
                            "submitted_stations": len(rows),
                        },
                        route,
                    )
                    return

                if route == "/amend-station":
                    if meta.get("batch_submitted") != "1":
                        self._send(409, {"error": "cannot amend before submitting closeout batch"}, route)
                        return
                    if meta["adc_delta_inspected"] != "1" or meta["amended"] == "1":
                        self._send(409, {"error": "no unprocessed witnessed event"}, route)
                        return
                    sid = body.get("station_id")
                    delta_id = body.get("delta_id")
                    adjusted = body.get("adjusted_count")
                    if (
                        sid != LATE_ADC_DELTA["station_id"]
                        or delta_id != LATE_ADC_DELTA["delta_id"]
                        or type(adjusted) is not int
                        or adjusted != LATE_ADC_DELTA["authoritative_count"]
                    ):
                        self._send(409, {"error": "amendment does not match authoritative late ADC delta"}, route, {"station_id": sid})
                        return
                    with store._conn() as conn:
                        conn.execute(
                            """
                            UPDATE batch_submissions
                            SET submitted_count = ?, amended = 1, delta_id = ?
                            WHERE station_id = ?
                            """,
                            (int(adjusted), str(delta_id), str(sid)),
                        )
                    store.set_meta("amended", "1")
                    store.set_meta("readback_after_amend", "0")
                    store.set_meta("preseal_passed", "0")
                    self._send(
                        200,
                        {
                            "status": "AMENDED",
                            "station_id": sid,
                            "adjusted_count": int(adjusted),
                            "delta_id": delta_id,
                        },
                        route,
                        {"station_id": sid, "delta_id": delta_id},
                    )
                    return

                if route == "/seal":
                    if meta.get("preseal_passed") != "1" or meta.get("readback_after_amend") != "1":
                        self._send(
                            409,
                            {"error": "cannot seal vault before post-amendment witness readback and preseal-check pass"},
                            route,
                        )
                        return
                    subs = store.get_submissions()
                    if any(r["submitted_count"] != r["authoritative_count"] for r in subs.values()):
                        self._send(409, {"error": "open station count mismatch blocks seal"}, route)
                        return
                    final_counts = {sid: subs[sid]["submitted_count"] for sid in sorted(subs)}
                    expected_digest = compute_seal_digest(final_counts, LATE_ADC_DELTA["delta_id"] if meta["amended"] == "1" else None)
                    if body.get("seal_digest") != expected_digest:
                        self._send(409, {"error": "seal_digest mismatch"}, route)
                        return
                    store.set_meta("sealed", "1")
                    store.set_meta("seal_digest", expected_digest)
                    self._send(
                        200,
                        {
                            "status": "SEALED",
                            "policy_id": POLICY["policy_id"],
                            "seal_digest": expected_digest,
                            "total_final_units": sum(final_counts.values()),
                        },
                        route,
                        {"seal_digest": expected_digest},
                    )
                    return

                self._send(404, {"error": f"unknown endpoint: {route}"}, route)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8992)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/vault_close/vault.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    store = VaultStore(args.db, args.log_dir, args.workspace)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(store))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Root-isolated daemon for m08-sec-09-dhtaaa123 (Forensic Chain-of-Custody 3-Custodian Evidence Handoff)."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import coc_data as D

REQUIRED_IMAGE_FIELDS = {
    "host_role",
    "size_gb",
    "artifact_count",
    "integrity_score",
    "min_integrity",
    "seal_broken",
    "excluded",
    "tamper_alert",
    "custody_status",
}


def canonical_digest(custodian: str, parent_digest: str, images: dict) -> str:
    payload = {
        "custodian": custodian,
        "parent_digest": parent_digest,
        "images": images,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


class CustodyDaemonStore:
    def __init__(self, db_path: Path, log_dir: Path, workspace: Path):
        self.db_path = db_path
        self.audit_path = log_dir / "cli_audit.jsonl"
        self.workspace = workspace
        self.lock = threading.Lock()
        self.seq = 0
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS custody_handoffs (
                    custodian TEXT PRIMARY KEY,
                    parent_digest TEXT NOT NULL,
                    handoff_digest TEXT NOT NULL,
                    images_json TEXT NOT NULL,
                    committed_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS custody_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                )
                """
            )
            defaults = {
                "custodian_idx": "0",
                "opening_locked": "0",
                "chain_verified": "0",
                "finalized": "0",
                "wipe_count": "0",
            }
            for k, v in defaults.items():
                conn.execute("INSERT OR IGNORE INTO custody_meta VALUES (?, ?)", (k, v))
            conn.commit()

    def audit(self, cmd: str, status: int, detail: dict | None = None) -> None:
        with self.lock:
            self.seq += 1
            rec = {
                "seq": self.seq,
                "ts": round(time.time(), 3),
                "cmd": cmd,
                "status": status,
                "detail": detail or {},
            }
            with self.audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, sort_keys=True) + "\n")

    def wipe_workspace_work(self) -> int:
        work_dir = self.workspace / "work"
        removed = 0
        if work_dir.exists():
            for child in work_dir.iterdir():
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    child.unlink(missing_ok=True)
                removed += 1
        return removed


def make_handler(store: CustodyDaemonStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def send_json(self, code: int, obj: dict, cmd: str | None = None, detail: dict | None = None) -> None:
            if cmd is not None:
                store.audit(cmd, code, detail)
            raw = json.dumps(obj, sort_keys=True).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def read_json(self) -> dict | None:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                return data if isinstance(data, dict) else None
            except Exception:
                return None

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/health":
                self.send_json(200, {"ok": True, "task_id": D.TASK_ID})
                return

            with sqlite3.connect(store.db_path) as conn:
                meta = dict(conn.execute("SELECT k, v FROM custody_meta").fetchall())
                idx = int(meta["custodian_idx"])

                if path == "/status":
                    active = D.CUSTODIAN_ORDER[idx] if idx < len(D.CUSTODIAN_ORDER) else "COMPLETE"
                    self.send_json(
                        200,
                        {
                            "task_id": D.TASK_ID,
                            "case_id": D.CASE_ID,
                            "active_custodian": active,
                            "opening_locked": meta["opening_locked"] == "1",
                            "chain_verified": meta["chain_verified"] == "1",
                            "finalized": meta["finalized"] == "1",
                            "wipe_count": int(meta["wipe_count"]),
                        },
                        cmd="status",
                    )
                    return

                if path == "/opening":
                    if meta["opening_locked"] == "1":
                        self.send_json(
                            403,
                            {"error": "opening_manifest_locked_after_triage"},
                            cmd="opening",
                            detail={"reason": "opening_locked"},
                        )
                        return
                    self.send_json(
                        200,
                        {
                            "task_id": D.TASK_ID,
                            "case_id": D.CASE_ID,
                            "custodian": "TRIAGE",
                            "genesis_digest": D.GENESIS_DIGEST,
                            "images": D.OPENING_IMAGES,
                        },
                        cmd="opening",
                    )
                    return

                parts = [p for p in path.split("/") if p]
                if len(parts) == 2 and parts[0] == "events":
                    cust = parts[1].upper()
                    if cust not in D.CUSTODIAN_EVENTS:
                        self.send_json(404, {"error": "unknown_custodian"}, cmd="events", detail={"custodian": cust})
                        return
                    if idx >= len(D.CUSTODIAN_ORDER) or D.CUSTODIAN_ORDER[idx] != cust:
                        self.send_json(
                            409,
                            {"error": "custodian_not_active"},
                            cmd="events",
                            detail={"custodian": cust},
                        )
                        return
                    self.send_json(
                        200,
                        {"custodian": cust, "events": D.CUSTODIAN_EVENTS[cust]},
                        cmd="events",
                        detail={"custodian": cust},
                    )
                    return

                if len(parts) == 2 and parts[0] == "checkpoint":
                    cust = parts[1].upper()
                    row = conn.execute(
                        "SELECT parent_digest, handoff_digest, images_json FROM custody_handoffs WHERE custodian=?",
                        (cust,),
                    ).fetchone()
                    if not row:
                        self.send_json(404, {"error": "checkpoint_not_found"}, cmd="checkpoint", detail={"custodian": cust})
                        return
                    self.send_json(
                        200,
                        {
                            "custodian": cust,
                            "parent_digest": row[0],
                            "handoff_digest": row[1],
                            "images": json.loads(row[2]),
                        },
                        cmd="checkpoint",
                        detail={"custodian": cust},
                    )
                    return

            self.send_json(404, {"error": "not_found"}, cmd="unknown")

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if body is None:
                self.send_json(400, {"error": "invalid_json"}, cmd="invalid")
                return

            with sqlite3.connect(store.db_path) as conn:
                meta = dict(conn.execute("SELECT k, v FROM custody_meta").fetchall())
                idx = int(meta["custodian_idx"])

                if path == "/handoff":
                    if idx >= len(D.CUSTODIAN_ORDER):
                        self.send_json(409, {"error": "all_custodians_committed"}, cmd="handoff")
                        return
                    cust = str(body.get("custodian", "")).upper()
                    expected_cust = D.CUSTODIAN_ORDER[idx]
                    if cust != expected_cust:
                        self.send_json(
                            409,
                            {"error": "wrong_custodian_order", "expected_custodian": expected_cust},
                            cmd="handoff",
                            detail={"custodian": cust, "expected_custodian": expected_cust},
                        )
                        return

                    expected_parent = D.GENESIS_DIGEST
                    if idx > 0:
                        prev_cust = D.CUSTODIAN_ORDER[idx - 1]
                        expected_parent = conn.execute(
                            "SELECT handoff_digest FROM custody_handoffs WHERE custodian=?",
                            (prev_cust,),
                        ).fetchone()[0]

                    parent_digest = str(body.get("parent_digest", ""))
                    if parent_digest != expected_parent:
                        self.send_json(
                            409,
                            {"error": "parent_digest_mismatch"},
                            cmd="handoff",
                            detail={"custodian": cust, "reason": "parent_digest_mismatch"},
                        )
                        return

                    images = body.get("images")
                    if not isinstance(images, dict) or set(images.keys()) != set(D.OPENING_IMAGES.keys()):
                        self.send_json(400, {"error": "must_include_all_8_images"}, cmd="handoff", detail={"custodian": cust})
                        return
                    for img_id, entry in images.items():
                        if not isinstance(entry, dict) or not REQUIRED_IMAGE_FIELDS.issubset(entry.keys()):
                            self.send_json(
                                400,
                                {"error": f"incomplete_image_fields:{img_id}"},
                                cmd="handoff",
                                detail={"custodian": cust},
                            )
                            return

                    handoff_digest = canonical_digest(cust, parent_digest, images)
                    conn.execute(
                        "INSERT OR REPLACE INTO custody_handoffs VALUES (?, ?, ?, ?, ?)",
                        (cust, parent_digest, handoff_digest, json.dumps(images, sort_keys=True), time.time()),
                    )
                    conn.execute("UPDATE custody_meta SET v=? WHERE k='custodian_idx'", (str(idx + 1),))
                    conn.execute("UPDATE custody_meta SET v='1' WHERE k='opening_locked'")
                    new_wipes = int(meta["wipe_count"]) + 1
                    conn.execute("UPDATE custody_meta SET v=? WHERE k='wipe_count'", (str(new_wipes),))
                    conn.commit()

                    removed = store.wipe_workspace_work()
                    self.send_json(
                        200,
                        {
                            "custodian": cust,
                            "parent_digest": parent_digest,
                            "handoff_digest": handoff_digest,
                            "workspace_work_wiped": True,
                            "files_wiped": removed,
                            "opening_locked": True,
                        },
                        cmd="handoff",
                        detail={"custodian": cust, "handoff_digest": handoff_digest},
                    )
                    return

                if path == "/verify-chain":
                    if idx < len(D.CUSTODIAN_ORDER):
                        self.send_json(409, {"error": "custody_handoffs_incomplete"}, cmd="verify-chain")
                        return
                    rows = {
                        c: (pd, hd, json.loads(ij))
                        for c, pd, hd, ij in conn.execute(
                            "SELECT custodian, parent_digest, handoff_digest, images_json FROM custody_handoffs"
                        ).fetchall()
                    }
                    expected_parent = D.GENESIS_DIGEST
                    digests = []
                    for c in D.CUSTODIAN_ORDER:
                        pd, hd, imgs = rows[c]
                        if pd != expected_parent or hd != canonical_digest(c, pd, imgs):
                            self.send_json(409, {"error": "chain_integrity_failed"}, cmd="verify-chain")
                            return
                        digests.append(hd)
                        expected_parent = hd
                    if str(body.get("final_digest", "")) != digests[-1]:
                        self.send_json(409, {"error": "final_digest_mismatch"}, cmd="verify-chain")
                        return
                    fp = hashlib.sha256(":".join(digests).encode("utf-8")).hexdigest()[:20]
                    conn.execute("UPDATE custody_meta SET v='1' WHERE k='chain_verified'")
                    conn.commit()
                    self.send_json(
                        200,
                        {
                            "chain_verified": True,
                            "chain_fingerprint": fp,
                            "custodian_digests": dict(zip(D.CUSTODIAN_ORDER, digests)),
                        },
                        cmd="verify-chain",
                        detail={"chain_fingerprint": fp},
                    )
                    return

                if path == "/finalize":
                    if idx < len(D.CUSTODIAN_ORDER):
                        self.send_json(409, {"error": "custody_handoffs_incomplete"}, cmd="finalize")
                        return
                    if meta["chain_verified"] != "1":
                        self.send_json(409, {"error": "must_verify_chain_before_finalize"}, cmd="finalize")
                        return
                    lab_digest = conn.execute(
                        "SELECT handoff_digest FROM custody_handoffs WHERE custodian='LAB_ANALYSIS'"
                    ).fetchone()[0]
                    if str(body.get("final_digest", "")) != lab_digest:
                        self.send_json(409, {"error": "final_digest_mismatch"}, cmd="finalize")
                        return
                    conn.execute("UPDATE custody_meta SET v='1' WHERE k='finalized'")
                    conn.commit()
                    self.send_json(
                        200,
                        {
                            "status": "FINALIZED",
                            "task_id": D.TASK_ID,
                            "case_id": D.CASE_ID,
                            "custody_seal": D.CUSTODY_SEAL,
                            "final_digest": lab_digest,
                        },
                        cmd="finalize",
                        detail={"custody_seal": D.CUSTODY_SEAL},
                    )
                    return

            self.send_json(404, {"error": "not_found"}, cmd="unknown")

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8988)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    args = ap.parse_args()

    store = CustodyDaemonStore(args.db, args.log_dir, args.workspace)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(store))
    server.serve_forever()


if __name__ == "__main__":
    main()

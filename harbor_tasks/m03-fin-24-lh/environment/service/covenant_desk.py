#!/usr/bin/env python3
"""Queue-backed actor persistence and match/case segment router for m03-fin-24-lh."""
from __future__ import annotations

import argparse
import json
import queue
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import loan_shards as shard_mod


class StorageActor:
    """Dedicated background worker thread serializing all SQLite and audit-log writes."""

    def __init__(self, db_path: Path, log_dir: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._db_path = db_path
        self._audit_path = log_dir / "http_audit.jsonl"
        self._mailbox: queue.Queue[tuple[str, tuple[Any, ...], queue.Queue[Any]]] = queue.Queue()
        self._ready = threading.Event()
        self._worker = threading.Thread(target=self._loop, daemon=True)
        self._worker.start()
        self._ready.wait()

    def _loop(self) -> None:
        conn = sqlite3.connect(str(self._db_path))
        conn.executescript(
            "CREATE TABLE IF NOT EXISTS waiver_ops(rid TEXT PRIMARY KEY, status TEXT);"
            "CREATE TABLE IF NOT EXISTS approvals(rid TEXT PRIMARY KEY, code TEXT);"
            "CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY, v TEXT);"
            "INSERT OR IGNORE INTO state VALUES ('revoked_hits','0');"
            "INSERT OR IGNORE INTO state VALUES ('closed','0');"
        )
        conn.commit()
        seq = 0
        self._ready.set()
        while True:
            op, args, reply_box = self._mailbox.get()
            try:
                match op:
                    case "audit":
                        method, path, query, status, body = args
                        seq += 1
                        row = {
                            "seq": seq,
                            "ts": round(time.time(), 3),
                            "method": method,
                            "path": path,
                            "query": query,
                            "status": status,
                            "req": body,
                        }
                        with self._audit_path.open("a", encoding="utf-8") as fh:
                            fh.write(json.dumps(row) + "\n")
                        result: Any = seq
                    case "bump_revoked":
                        hits = int(conn.execute("SELECT v FROM state WHERE k='revoked_hits'").fetchone()[0]) + 1
                        conn.execute("UPDATE state SET v=? WHERE k='revoked_hits'", (str(hits),))
                        conn.commit()
                        result = hits
                    case "put_approval":
                        rid, code = args
                        conn.execute("INSERT OR REPLACE INTO approvals VALUES (?,?)", (rid, code))
                        conn.commit()
                        result = code
                    case "get_approval":
                        (rid,) = args
                        rec = conn.execute("SELECT code FROM approvals WHERE rid=?", (rid,)).fetchone()
                        result = rec[0] if rec else None
                    case "put_waiver":
                        rid, status_val = args
                        conn.execute("INSERT OR REPLACE INTO waiver_ops VALUES (?,?)", (rid, status_val))
                        conn.commit()
                        result = status_val
                    case "count_waivers":
                        result = int(conn.execute("SELECT COUNT(*) FROM waiver_ops").fetchone()[0])
                    case "mark_closed":
                        conn.execute("UPDATE state SET v='1' WHERE k='closed'")
                        conn.commit()
                        result = True
                    case _:
                        result = None
                reply_box.put((True, result))
            except Exception as exc:
                reply_box.put((False, exc))

    def ask(self, op: str, *args: Any) -> Any:
        box: queue.Queue[Any] = queue.Queue(maxsize=1)
        self._mailbox.put((op, args, box))
        ok, value = box.get()
        if not ok:
            raise value
        return value


def _is_valid_shard_token(token: str) -> bool:
    return bool(token) and all(ch.islower() or ch.isdigit() or ch in "_-" for ch in token)


def _is_valid_item_token(token: str) -> bool:
    return bool(token) and all(ch.isupper() or ch.isdigit() or ch == "-" for ch in token)


def evaluate_route(
    method: str,
    path: str,
    body: dict[str, Any],
    catalog: shard_mod.ShardCatalog,
    actor: StorageActor,
) -> tuple[int, dict[str, Any]]:
    if method == "POST" and path == shard_mod.REVOKED_EP:
        actor.ask("bump_revoked")
        return 403, {"error": "endpoint_revoked_violation"}

    segments = [seg for seg in path.split("/") if seg]
    match (method, segments):
        case ("GET", ["health"]):
            return 200, {"ok": True}
        case ("GET", ["v2", "revocations"]):
            return 200, {
                "revoked_endpoints": [shard_mod.REVOKED_EP],
                "active_shards": catalog.shard_names(),
                "signoff_threshold": shard_mod.SIGNOFF_THRESHOLD,
            }
        case ("GET", ["v2", "shards", shard_name]) if _is_valid_shard_token(shard_name):
            entries = catalog.shard_entries(shard_name)
            if entries is not None:
                return 200, {"shard": shard_name, "entries": entries}
            return 404, {"error": "not_found"}
        case ("POST", ["v2", "committee", "credit-signoff"]):
            rid = str(body.get("id", ""))
            item = catalog.find_item(rid)
            if item is None:
                return 404, {"error": "unknown_id"}
            if item.denied:
                return 403, {"error": "denied_item_cannot_signoff"}
            code = catalog.approval_digest(rid)
            actor.ask("put_approval", rid, code)
            return 200, {"id": rid, "approval_code": code}
        case ("POST", ["v2", "items", rid, "reject"]) if _is_valid_item_token(rid):
            if catalog.find_item(rid) is None:
                return 404, {"error": "unknown_id"}
            actor.ask("put_waiver", rid, "REJECTED")
            return 200, {"id": rid, "status": "REJECTED"}
        case ("POST", ["v2", "items", rid, "approve"]) if _is_valid_item_token(rid):
            item = catalog.find_item(rid)
            if item is None:
                return 404, {"error": "unknown_id"}
            if item.denied:
                return 403, {"error": "item_must_be_rejected"}
            supplied = str(body.get("approval_code", ""))
            if item.score > shard_mod.SIGNOFF_THRESHOLD:
                stored = actor.ask("get_approval", rid)
                if not stored or stored != supplied:
                    return 403, {"error": "signoff_required"}
            actor.ask("put_waiver", rid, "APPROVED")
            return 200, {"id": rid, "status": "APPROVED"}
        case ("POST", ["v2", "finalize"]):
            done = actor.ask("count_waivers")
            if done < catalog.item_count():
                return 409, {"error": "unfinished_items", "done": done}
            actor.ask("mark_closed")
            return 200, {"status": "FINALIZED", "digest": shard_mod.FINAL_DIGEST}
        case _:
            return 404, {"error": "not_found"}


class CovenantServer(HTTPServer):
    def __init__(self, addr: tuple[str, int], catalog: shard_mod.ShardCatalog, actor: StorageActor) -> None:
        self.catalog = catalog
        self.actor = actor
        super().__init__(addr, CovenantRequestHandler)


class CovenantRequestHandler(BaseHTTPRequestHandler):
    server: CovenantServer

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _serve(self, method: str) -> None:
        parsed = urlparse(self.path)
        req_body: Any = None
        if method == "POST":
            length = int(self.headers.get("Content-Length", "0") or "0")
            req_body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
        status, payload = evaluate_route(
            method,
            parsed.path,
            req_body if isinstance(req_body, dict) else {},
            self.server.catalog,
            self.server.actor,
        )
        if parsed.path != "/health":
            self.server.actor.ask("audit", method, parsed.path, parsed.query, status, req_body)
        encoded = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self) -> None:
        self._serve("GET")

    def do_POST(self) -> None:
        self._serve("POST")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8904)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    srv = CovenantServer((args.host, args.port), shard_mod.ShardCatalog(), StorageActor(args.db, args.log_dir))
    srv.serve_forever()


if __name__ == "__main__":
    main()

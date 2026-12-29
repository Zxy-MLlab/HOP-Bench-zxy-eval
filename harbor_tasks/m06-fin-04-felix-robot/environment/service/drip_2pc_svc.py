#!/usr/bin/env python3
"""Root-isolated Equity DRIP 2PC daemon with dual-mode fault injection (m06-fin-04-felix-robot)."""
from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import drip_seed as S


class DripStore:
    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self.state_dir = state_dir
        self.log_file = log_dir / "drip_2pc_audit.jsonl"
        self.lock = threading.RLock()
        self.seq = 0
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self.holders = {h["account_id"]: h for h in S.HOLDERS}
        self.staged: set[str] = set()
        self.allocated: dict[str, float] = {}
        self.faults_fired: set[str] = set()
        self.finalized: dict | None = None

    def save(self) -> None:
        (self.state_dir / "drip_state.json").write_text(
            json.dumps(
                {
                    "staged": sorted(self.staged),
                    "allocated": self.allocated,
                    "finalized": self.finalized,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    def audit(self, method: str, path: str, status: int, req: dict | None = None, note: str = "") -> None:
        with self.lock:
            self.seq += 1
            rec = {
                "seq": self.seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": status,
                "req": req,
                "note": note,
            }
            with self.log_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")


def make_handler(store: DripStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def reply(self, code: int, payload: dict, req_body: dict | None = None, note: str = "") -> None:
            path = urlparse(self.path).path
            if path != "/health":
                store.audit(self.command, path, code, req_body, note)
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0"))
            return json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/health":
                self.reply(200, {"ok": True})
                return
            if path == "/api/drip/holders":
                self.reply(200, {"ticker": S.TICKER, "holders": S.HOLDERS})
                return
            if path == "/api/drip/nav":
                self.reply(200, {"ticker": S.TICKER, "nav_usd": S.NAV_USD})
                return
            if path == "/api/drip/ledger":
                items = [{"account_id": k, "shares": store.allocated[k]} for k in sorted(store.allocated)]
                self.reply(200, {"allocations": items})
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()

            if path == "/api/drip/stage":
                aid = str(body.get("account_id", ""))
                if aid not in store.holders:
                    self.reply(404, {"error": "unknown_account", "account_id": aid}, body)
                    return
                if store.holders[aid]["status"] != "ELIGIBLE":
                    self.reply(400, {"error": "tax_hold_ineligible", "account_id": aid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock:
                    if aid in store.staged:
                        self.reply(409, {"error": "duplicate_stage", "account_id": aid}, body, "DUPLICATE_ATTEMPT")
                        return
                    store.staged.add(aid)
                    store.save()
                self.reply(200, {"account_id": aid, "state": "STAGED"}, body)
                return

            if path == "/api/drip/allocate":
                aid = str(body.get("account_id", ""))
                if aid not in store.holders:
                    self.reply(404, {"error": "unknown_account", "account_id": aid}, body)
                    return
                if store.holders[aid]["status"] != "ELIGIBLE":
                    self.reply(400, {"error": "tax_hold_ineligible", "account_id": aid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock:
                    if aid in store.allocated:
                        self.reply(409, {"error": "duplicate_allocation", "account_id": aid}, body, "DUPLICATE_ATTEMPT")
                        return
                    if aid not in store.staged:
                        self.reply(400, {"error": "account_not_staged", "account_id": aid}, body)
                        return
                    if aid == S.PRE_COMMIT_503_ACCOUNT and aid not in store.faults_fired:
                        store.faults_fired.add(aid)
                        self.reply(
                            503,
                            {"error": "transfer_agent_unavailable", "fault_mode": "fault_pre_commit", "committed": False, "account_id": aid},
                            body,
                            "INJECTED_503",
                        )
                        return
                    shares = round(store.holders[aid]["dividend_usd"] / S.NAV_USD, 4)
                    store.allocated[aid] = shares
                    store.save()
                    if aid == S.POST_COMMIT_504_ACCOUNT and aid not in store.faults_fired:
                        store.faults_fired.add(aid)
                        self.reply(
                            504,
                            {"error": "custodian_gateway_timeout", "fault_mode": "fault_post_commit", "account_id": aid},
                            body,
                            "INJECTED_504",
                        )
                        return
                self.reply(200, {"status": "ALLOCATED", "account_id": aid, "shares": shares}, body)
                return

            if path == "/api/drip/finalize":
                with store.lock:
                    ids = sorted(store.allocated.keys())
                    tot = round(sum(store.allocated.values()), 4)
                    store.finalized = {
                        "finalized": True,
                        "allocated_count": len(ids),
                        "allocated_accounts": ids,
                        "total_shares": tot,
                        "attestation": S.ATTESTATION,
                    }
                    store.save()
                self.reply(200, store.finalized, body)
                return

            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9017)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_handler(DripStore(a.state_dir, a.log_dir))).serve_forever()


if __name__ == "__main__":
    main()

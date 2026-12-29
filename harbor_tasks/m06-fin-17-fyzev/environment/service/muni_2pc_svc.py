#!/usr/bin/env python3
"""Root-isolated Municipal Bond Coupon 2PC Clearing daemon with dual-mode fault injection (m06-fin-17-fyzev)."""
from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import muni_seed as S


class MuniStore:
    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self.state_dir = state_dir
        self.log_file = log_dir / "muni_2pc_audit.jsonl"
        self.lock = threading.RLock()
        self.seq = 0
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self.lots = {lt["lot_id"]: lt for lt in S.LOTS}
        self.earmarked: set[str] = set()
        self.disbursed: dict[str, dict] = {}
        self.faults_fired: set[str] = set()
        self.closed: dict | None = None

    def save(self) -> None:
        (self.state_dir / "muni_state.json").write_text(
            json.dumps(
                {
                    "earmarked": sorted(self.earmarked),
                    "disbursed": self.disbursed,
                    "closed": self.closed,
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


def make_handler(store: MuniStore):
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
            if path == "/api/muni/lots":
                self.reply(200, {"clearing_cycle": S.CLEARING_CYCLE, "lots": S.LOTS})
                return
            if path == "/api/muni/escrow":
                self.reply(200, {"clearing_cycle": S.CLEARING_CYCLE, "escrow_cents": S.ESCROW_CENTS})
                return
            if path == "/api/muni/paid":
                items = [store.disbursed[k] for k in sorted(store.disbursed)]
                self.reply(200, {"paid": items})
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()

            if path == "/api/muni/earmark":
                lid = str(body.get("lot_id", ""))
                if lid not in store.lots:
                    self.reply(404, {"error": "unknown_lot", "lot_id": lid}, body)
                    return
                if store.lots[lid]["status"] != "ACTIVE":
                    self.reply(400, {"error": "matured_lot_ineligible", "lot_id": lid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock:
                    if lid in store.earmarked:
                        self.reply(409, {"error": "duplicate_earmark", "lot_id": lid}, body, "DUPLICATE_ATTEMPT")
                        return
                    store.earmarked.add(lid)
                    store.save()
                self.reply(200, {"lot_id": lid, "state": "EARMARKED"}, body)
                return

            if path == "/api/muni/disburse":
                lid = str(body.get("lot_id", ""))
                if lid not in store.lots:
                    self.reply(404, {"error": "unknown_lot", "lot_id": lid}, body)
                    return
                if store.lots[lid]["status"] != "ACTIVE":
                    self.reply(400, {"error": "matured_lot_ineligible", "lot_id": lid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock:
                    if lid in store.disbursed:
                        self.reply(409, {"error": "duplicate_disbursement", "lot_id": lid}, body, "DUPLICATE_ATTEMPT")
                        return
                    if lid not in store.earmarked:
                        self.reply(400, {"error": "lot_not_earmarked", "lot_id": lid}, body)
                        return
                    if lid == S.PRE_COMMIT_503_LOT and lid not in store.faults_fired:
                        store.faults_fired.add(lid)
                        self.reply(
                            503,
                            {"error": "fedwire_relay_busy", "fault_mode": "fault_pre_commit", "committed": False, "lot_id": lid},
                            body,
                            "INJECTED_503",
                        )
                        return
                    wire_ref = f"WIRE-{lid}"
                    rec = {"lot_id": lid, "wire_ref": wire_ref, "coupon_cents": store.lots[lid]["coupon_cents"]}
                    store.disbursed[lid] = rec
                    store.save()
                    if lid == S.POST_COMMIT_504_LOT and lid not in store.faults_fired:
                        store.faults_fired.add(lid)
                        self.reply(
                            504,
                            {"error": "dtc_ack_timeout", "fault_mode": "fault_post_commit", "lot_id": lid},
                            body,
                            "INJECTED_504",
                        )
                        return
                self.reply(200, {"status": "DISBURSED", **rec}, body)
                return

            if path == "/api/muni/close":
                with store.lock:
                    ids = sorted(store.disbursed.keys())
                    tot = sum(int(store.disbursed[k]["coupon_cents"]) for k in ids)
                    store.closed = {
                        "closed": True,
                        "disbursed_count": len(ids),
                        "disbursed_lots": ids,
                        "total_coupon_cents": tot,
                        "dtc_seal": S.DTC_SEAL,
                    }
                    store.save()
                self.reply(200, store.closed, body)
                return

            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9019)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_handler(MuniStore(a.state_dir, a.log_dir))).serve_forever()


if __name__ == "__main__":
    main()

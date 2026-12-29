#!/usr/bin/env python3
"""Root-isolated 4-epoch zero-trust egress streaming daemon (m04-sec-11-lh)."""
from __future__ import annotations
import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import egr_seed as S

EPOCHS = ["E1", "E2", "E3", "E4"]


class EgressStore:
    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self.state_dir = state_dir
        self.log_file = log_dir / "egress_audit.jsonl"
        self.verify_file = state_dir / "verifications.json"
        self.quota_file = state_dir / "quota_check.json"
        self.commit_file = state_dir / "committed.json"
        self.lock = threading.Lock()
        self.seq = 0
        self.verified: dict[str, str] = {}
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)

    def audit(self, method: str, path: str, status: int, body: dict | None = None) -> None:
        with self.lock:
            self.seq += 1
            rec = {"seq": self.seq, "ts": round(time.time(), 3), "method": method, "path": path, "status": status, "req": body}
            with self.log_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")

    def save_verify(self, eid: str, change_id: str) -> None:
        with self.lock:
            self.verified[eid] = change_id
            self.verify_file.write_text(json.dumps(self.verified, indent=2) + "\n", encoding="utf-8")

    def save_quota(self, total: int) -> None:
        with self.lock:
            self.quota_file.write_text(json.dumps({"checked": True, "total_egress_risk": int(total)}, indent=2) + "\n", encoding="utf-8")

    def save_commit(self, total: int, zones: list[str]) -> None:
        with self.lock:
            self.commit_file.write_text(json.dumps({
                "committed": True,
                "total_egress_risk": int(total),
                "active_zones": sorted(zones),
                "commit_seal": S.COMMIT_SEAL,
            }, indent=2) + "\n", encoding="utf-8")


def build_epoch_stream(eid: str) -> dict:
    idx = EPOCHS.index(eid)
    flows = [
        {
            "tag": "FLOW_LOG_NOMINAL",
            "epoch": eid,
            "seq": i,
            "gateway": f"envoy-egress-{eid.lower()}-{(i % 8) + 1:02d}",
            "detail": (
                f"[{eid} Micro-Perimeter Probe #{i:03d}] Inspected mTLS SNI allowlist and "
                f"eBPF socket filter hash on egress node #{i % 15}; zero CIDR expansion, "
                f"wildcard exception grant, or VPC zone retirement event observed."
            ),
        }
        for i in range(1, 255)
    ]
    flows.insert(122 + idx * 6, S.CHANGES[eid])
    return {"epoch": eid, "flow_count": len(flows), "flows": flows}


def make_handler(store: EgressStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def reply(self, code: int, obj: dict, req_body: dict | None = None) -> None:
            path = urlparse(self.path).path
            if path != "/health":
                store.audit(self.command, path, code, req_body)
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def read_json(self) -> dict:
            n = int(self.headers.get("Content-Length", "0"))
            return json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/health":
                self.reply(200, {"ok": True})
                return
            if path == "/api/egress/zones":
                self.reply(200, {"wildcard_penalty": S.WILDCARD_PENALTY, "epochs": EPOCHS, "zones": S.ZONES})
                return
            if path.startswith("/api/egress/epoch/"):
                eid = path.split("/")[-1].upper()
                if eid not in EPOCHS:
                    self.reply(404, {"error": "unknown_epoch"})
                    return
                self.reply(200, build_epoch_stream(eid))
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if path.startswith("/api/egress/verify/"):
                eid = path.split("/")[-1].upper()
                if eid not in EPOCHS:
                    self.reply(404, {"error": "unknown_epoch"}, body)
                    return
                store.save_verify(eid, str(body.get("change_id", "")))
                self.reply(200, {"epoch": eid, "verified": True}, body)
                return
            if path == "/api/egress/quotas":
                tot = int(body.get("total_egress_risk", -1))
                store.save_quota(tot)
                self.reply(200, {"quota_status": "WITHIN_CEILING", "total_egress_risk": tot}, body)
                return
            if path == "/api/egress/commit":
                store.save_commit(int(body.get("total_egress_risk", -1)), body.get("active_zones") or [])
                self.reply(200, {"status": "COMMITTED", "commit_seal": S.COMMIT_SEAL}, body)
                return
            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9052)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(EgressStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()

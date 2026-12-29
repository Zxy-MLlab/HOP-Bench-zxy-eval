#!/usr/bin/env python3
"""Root-isolated 4-cycle Cloud IAM hygiene streaming daemon (m04-sec-06-kindness-7)."""
from __future__ import annotations
import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import iam_seed as S

CYCLES = ["C1", "C2", "C3", "C4"]


class IamStore:
    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self.state_dir = state_dir
        self.log_file = log_dir / "iam_audit.jsonl"
        self.acks_file = state_dir / "acks.json"
        self.seal_file = state_dir / "sealed.json"
        self.lock = threading.Lock()
        self.seq = 0
        self.acks: dict[str, str] = {}
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)

    def audit(self, method: str, path: str, status: int, body: dict | None = None) -> None:
        with self.lock:
            self.seq += 1
            rec = {"seq": self.seq, "ts": round(time.time(), 3), "method": method, "path": path, "status": status, "req": body}
            with self.log_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")

    def record_ack(self, cid: str, mandate_id: str) -> None:
        with self.lock:
            self.acks[cid] = mandate_id
            self.acks_file.write_text(json.dumps(self.acks, indent=2) + "\n", encoding="utf-8")

    def record_seal(self, total: int, active_ous: list[str]) -> None:
        with self.lock:
            self.seal_file.write_text(json.dumps({
                "sealed": True,
                "total_hygiene_debt": int(total),
                "active_ous": sorted(active_ous),
                "archive_seal": S.ARCHIVE_SEAL,
            }, indent=2) + "\n", encoding="utf-8")


def build_cycle_payload(cid: str) -> dict:
    idx = CYCLES.index(cid)
    records = [
        {
            "tag": "CREDENTIAL_SCAN_NOISE",
            "cycle": cid,
            "seq": i,
            "scanner": f"iam-access-analyzer-{cid.lower()}-{(i % 6) + 1:02d}",
            "detail": (
                f"[{cid} IAM Hygiene Sweep #{i:03d}] Audited federated STS token TTLs and "
                f"service-principal key age across partition #{i % 13}; no stale-key delta, "
                f"MFA exemption change, or organizational-unit lifecycle mutation recorded."
            ),
        }
        for i in range(1, 255)
    ]
    records.insert(110 + idx * 9, S.MANDATES[cid])
    return {"cycle": cid, "count": len(records), "records": records}


def make_handler(store: IamStore):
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
            if path == "/api/iam/policy":
                self.reply(200, S.POLICY)
                return
            if path == "/api/iam/ous":
                self.reply(200, {"ous": S.OUS})
                return
            if path.startswith("/api/iam/cycle/"):
                cid = path.split("/")[-1].upper()
                if cid not in CYCLES:
                    self.reply(404, {"error": "unknown_cycle"})
                    return
                self.reply(200, build_cycle_payload(cid))
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if path.startswith("/api/iam/ack/"):
                cid = path.split("/")[-1].upper()
                if cid not in CYCLES:
                    self.reply(404, {"error": "unknown_cycle"}, body)
                    return
                mid = str(body.get("mandate_id", ""))
                store.record_ack(cid, mid)
                self.reply(200, {"cycle": cid, "acknowledged": mid}, body)
                return
            if path == "/api/iam/seal":
                store.record_seal(int(body.get("total_hygiene_debt", -1)), body.get("active_ous") or [])
                self.reply(200, {"status": "SEALED", "archive_seal": S.ARCHIVE_SEAL}, body)
                return
            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9050)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(IamStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()

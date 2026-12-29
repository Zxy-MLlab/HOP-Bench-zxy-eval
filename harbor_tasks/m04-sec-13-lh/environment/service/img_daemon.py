#!/usr/bin/env python3
"""Root-isolated 4-sprint container vulnerability waiver streaming daemon (m04-sec-13-lh)."""
from __future__ import annotations
import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import img_seed as S

SPRINTS = ["SP1", "SP2", "SP3", "SP4"]


class ImgStore:
    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self.state_dir = state_dir
        self.log_file = log_dir / "img_audit.jsonl"
        self.ack_file = state_dir / "sprint_acks.json"
        self.verify_file = state_dir / "waiver_verify.json"
        self.seal_file = state_dir / "audit_seal.json"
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

    def save_ack(self, sp: str, waiver_id: str) -> None:
        with self.lock:
            self.acks[sp] = waiver_id
            self.ack_file.write_text(json.dumps(self.acks, indent=2) + "\n", encoding="utf-8")

    def save_verify(self, total: int, active: list[str]) -> None:
        with self.lock:
            self.verify_file.write_text(json.dumps({
                "verified": True,
                "total_waiver_exposure": int(total),
                "active_repos": sorted(active),
            }, indent=2) + "\n", encoding="utf-8")

    def save_seal(self, total: int) -> None:
        with self.lock:
            self.seal_file.write_text(json.dumps({
                "sealed": True,
                "total_waiver_exposure": int(total),
                "audit_seal": S.AUDIT_SEAL,
            }, indent=2) + "\n", encoding="utf-8")


def build_sprint_stream(sp: str) -> dict:
    idx = SPRINTS.index(sp)
    events = [
        {
            "tag": "SBOM_SCAN_NOMINAL",
            "sprint": sp,
            "seq": i,
            "scanner": f"trivy-runner-{sp.lower()}-{(i % 8) + 1:02d}",
            "detail": (
                f"[{sp} Multi-Cloud SBOM Sweep #{i:03d}] Verified Cosign signature digest and "
                f"OCI layer manifest #{i % 19} across registry mirror; zero critical CVE waiver "
                f"extension, base-layer regression, or repository retirement event detected."
            ),
        }
        for i in range(1, 261)
    ]
    events.insert(118 + idx * 8, S.DIRECTIVES[sp])
    return {"sprint": sp, "event_count": len(events), "events": events}


def make_handler(store: ImgStore):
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
            if path == "/api/img/policy":
                self.reply(200, {"layer_weight": S.LAYER_WEIGHT, "sprints": SPRINTS})
                return
            if path == "/api/img/repos":
                self.reply(200, {"repos": S.REPOS})
                return
            if path.startswith("/api/img/sprint/"):
                sp = path.split("/")[-1].upper()
                if sp not in SPRINTS:
                    self.reply(404, {"error": "unknown_sprint"})
                    return
                self.reply(200, build_sprint_stream(sp))
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if path.startswith("/api/img/ack/"):
                sp = path.split("/")[-1].upper()
                if sp not in SPRINTS:
                    self.reply(404, {"error": "unknown_sprint"}, body)
                    return
                store.save_ack(sp, str(body.get("waiver_id", "")))
                self.reply(200, {"sprint": sp, "acked": True}, body)
                return
            if path == "/api/img/verify-waivers":
                store.save_verify(int(body.get("total_waiver_exposure", -1)), body.get("active_repos") or [])
                self.reply(200, {"status": "VERIFIED"}, body)
                return
            if path == "/api/img/seal":
                store.save_seal(int(body.get("total_waiver_exposure", -1)))
                self.reply(200, {"status": "SEALED", "audit_seal": S.AUDIT_SEAL}, body)
                return
            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9054)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(ImgStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()

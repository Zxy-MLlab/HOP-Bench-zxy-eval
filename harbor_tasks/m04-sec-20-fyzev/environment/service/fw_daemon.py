#!/usr/bin/env python3
"""Root-isolated 4-epoch multi-region firewall shadow-audit streaming daemon (m04-sec-20-fyzev)."""
from __future__ import annotations
import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import fw_seed as S

EPOCHS = ["E1", "E2", "E3", "E4"]


class FwStore:
    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self.state_dir = state_dir
        self.log_file = log_dir / "fw_audit.jsonl"
        self.verify_file = state_dir / "epoch_verifications.json"
        self.eval_file = state_dir / "evaluation.json"
        self.gate_file = state_dir / "policy_gate.json"
        self.seal_file = state_dir / "ledger_seal.json"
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

    def save_verify(self, eid: str, amendment_id: str) -> None:
        with self.lock:
            self.verified[eid] = amendment_id
            self.verify_file.write_text(json.dumps(self.verified, indent=2) + "\n", encoding="utf-8")

    def save_eval(self, total: int) -> None:
        with self.lock:
            self.eval_file.write_text(json.dumps({"evaluated": True, "total_shadow_risk": int(total)}, indent=2) + "\n", encoding="utf-8")

    def save_gate(self, active: list[str], decomm: list[str]) -> None:
        with self.lock:
            self.gate_file.write_text(json.dumps({
                "gate_passed": True,
                "active_firewalls": sorted(active),
                "decommissioned_firewalls": sorted(decomm),
            }, indent=2) + "\n", encoding="utf-8")

    def save_seal(self, total: int) -> None:
        with self.lock:
            self.seal_file.write_text(json.dumps({
                "sealed": True,
                "total_shadow_risk": int(total),
                "ledger_seal": S.LEDGER_SEAL,
            }, indent=2) + "\n", encoding="utf-8")


def build_epoch_stream(eid: str) -> dict:
    idx = EPOCHS.index(eid)
    hits = [
        {
            "tag": "RULE_HIT_NOMINAL",
            "epoch": eid,
            "seq": i,
            "appliance": f"panos-fw-{eid.lower()}-{(i % 8) + 1:02d}",
            "detail": (
                f"[{eid} Firewall Shadow-Audit Sample #{i:03d}] Matched pinned stateful L4/L7 "
                f"rule table #{i % 19} with clean deny-by-default tail; zero shadow-rule prune, "
                f"ANY/ANY fallback hit, zone-weight promotion, or appliance retirement detected."
            ),
        }
        for i in range(1, 261)
    ]
    hits.insert(120 + idx * 7, S.AMENDMENTS[eid])
    return {"epoch": eid, "hit_count": len(hits), "hits": hits}


def make_handler(store: FwStore):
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
            if path == "/api/fw/firewalls":
                self.reply(200, {"firewalls": S.FIREWALLS})
                return
            if path == "/api/fw/scoring":
                self.reply(200, {"any_any_penalty": S.ANY_ANY_PENALTY, "epochs": EPOCHS})
                return
            if path.startswith("/api/fw/epoch/"):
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
            if path.startswith("/api/fw/verify/"):
                eid = path.split("/")[-1].upper()
                if eid not in EPOCHS:
                    self.reply(404, {"error": "unknown_epoch"}, body)
                    return
                store.save_verify(eid, str(body.get("amendment_id", "")))
                self.reply(200, {"epoch": eid, "verified": True}, body)
                return
            if path == "/api/fw/evaluate":
                tot = int(body.get("total_shadow_risk", -1))
                store.save_eval(tot)
                self.reply(200, {"status": "EVALUATED", "total_shadow_risk": tot}, body)
                return
            if path == "/api/fw/policy-gate":
                store.save_gate(body.get("active_firewalls") or [], body.get("decommissioned_firewalls") or [])
                self.reply(200, {"status": "GATE_PASSED"}, body)
                return
            if path == "/api/fw/seal":
                store.save_seal(int(body.get("total_shadow_risk", -1)))
                self.reply(200, {"status": "SEALED", "ledger_seal": S.LEDGER_SEAL}, body)
                return
            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9058)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(FwStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Root-isolated 4-cycle HSM key-usage quota streaming daemon (m04-sec-16-kindness-7)."""
from __future__ import annotations
import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import hsm_seed as S

CYCLES = ["C1", "C2", "C3", "C4"]


class HsmStore:
    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self.state_dir = state_dir
        self.log_file = log_dir / "hsm_audit.jsonl"
        self.confirm_file = state_dir / "confirmations.json"
        self.quota_file = state_dir / "quota_audit.json"
        self.compliance_file = state_dir / "compliance.json"
        self.seal_file = state_dir / "archive_seal.json"
        self.lock = threading.Lock()
        self.seq = 0
        self.confirms: dict[str, str] = {}
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)

    def audit(self, method: str, path: str, status: int, body: dict | None = None) -> None:
        with self.lock:
            self.seq += 1
            rec = {"seq": self.seq, "ts": round(time.time(), 3), "method": method, "path": path, "status": status, "req": body}
            with self.log_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")

    def save_confirm(self, cid: str, directive_id: str) -> None:
        with self.lock:
            self.confirms[cid] = directive_id
            self.confirm_file.write_text(json.dumps(self.confirms, indent=2) + "\n", encoding="utf-8")

    def save_quota(self, total: int) -> None:
        with self.lock:
            self.quota_file.write_text(json.dumps({"audited": True, "total_quota_units": int(total)}, indent=2) + "\n", encoding="utf-8")

    def save_compliance(self, active: list[str], zeroized: list[str]) -> None:
        with self.lock:
            self.compliance_file.write_text(json.dumps({
                "compliant": True,
                "active_partitions": sorted(active),
                "zeroized_partitions": sorted(zeroized),
            }, indent=2) + "\n", encoding="utf-8")

    def save_seal(self, total: int) -> None:
        with self.lock:
            self.seal_file.write_text(json.dumps({
                "sealed": True,
                "total_quota_units": int(total),
                "archive_seal": S.ARCHIVE_SEAL,
            }, indent=2) + "\n", encoding="utf-8")


def build_cycle_stream(cid: str) -> dict:
    idx = CYCLES.index(cid)
    ops = [
        {
            "tag": "PKCS11_OP_NOMINAL",
            "cycle": cid,
            "seq": i,
            "slot": f"hsm-slot-{cid.lower()}-{(i % 8) + 1:02d}",
            "detail": (
                f"[{cid} FIPS-140-3 Hardware Audit #{i:03d}] Executed C_Sign/C_Unwrap self-test "
                f"and tamper-mesh voltage check on module #{i % 13}; key inventory unchanged with "
                f"zero rotation prune, export-flag grant, tier escalation, or zeroization event."
            ),
        }
        for i in range(1, 261)
    ]
    ops.insert(116 + idx * 7, S.DIRECTIVES[cid])
    return {"cycle": cid, "op_count": len(ops), "ops": ops}


def make_handler(store: HsmStore):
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
            if path == "/api/hsm/partitions":
                self.reply(200, {"exportable_surcharge": S.EXPORTABLE_SURCHARGE, "cycles": CYCLES, "partitions": S.PARTITIONS})
                return
            if path.startswith("/api/hsm/cycle/"):
                cid = path.split("/")[-1].upper()
                if cid not in CYCLES:
                    self.reply(404, {"error": "unknown_cycle"})
                    return
                self.reply(200, build_cycle_stream(cid))
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if path.startswith("/api/hsm/confirm/"):
                cid = path.split("/")[-1].upper()
                if cid not in CYCLES:
                    self.reply(404, {"error": "unknown_cycle"}, body)
                    return
                store.save_confirm(cid, str(body.get("directive_id", "")))
                self.reply(200, {"cycle": cid, "confirmed": True}, body)
                return
            if path == "/api/hsm/audit-quotas":
                tot = int(body.get("total_quota_units", -1))
                store.save_quota(tot)
                self.reply(200, {"status": "AUDITED", "total_quota_units": tot}, body)
                return
            if path == "/api/hsm/compliance":
                store.save_compliance(body.get("active_partitions") or [], body.get("zeroized_partitions") or [])
                self.reply(200, {"status": "COMPLIANT"}, body)
                return
            if path == "/api/hsm/archive-seal":
                store.save_seal(int(body.get("total_quota_units", -1)))
                self.reply(200, {"status": "SEALED", "archive_seal": S.ARCHIVE_SEAL}, body)
                return
            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9056)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(HsmStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()

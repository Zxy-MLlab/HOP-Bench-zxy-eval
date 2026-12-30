#!/usr/bin/env python3
"""Root-isolated 4-volume streaming corporate bond archive daemon (m04-fin-02)."""
from __future__ import annotations
import argparse, json, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import bond_catalog as C

QUARTERS = ["Q1", "Q2", "Q3", "Q4"]


class BondArchiveDaemon:
    def __init__(self, state_dir: Path, log_dir: Path):
        self.state_dir = state_dir
        self.lf = log_dir / "cli_audit.jsonl"
        self.lock = threading.Lock()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)

    def audit(self, cmd: str, ok: bool, info: dict):
        seq = sum(1 for _ in self.lf.open("r", encoding="utf-8")) + 1 if self.lf.exists() else 1
        with self.lf.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"seq": seq, "ts": round(time.time(), 3), "cmd": cmd, "ok": ok, "info": info}) + "\n")

    def build_volume(self, q: str) -> list[dict]:
        # Stream ~55 KB of realistic fixed-income trustee commentary per quarter (>220 KB total across Q1-Q4)
        filler = [
            {
                "tag": "TRUSTEE_MEMO",
                "quarter": q,
                "seq": i,
                "note": (
                    f"[{q} Trustee Bulletin #{i:03d}] Routine paying-agent verification completed for corporate indenture "
                    f"sub-account #{i % 17}; DTC book-entry reconciliation matched depository snapshot with zero variance; "
                    f"no coupon rate modification, partial redemption, or default event declared under this notice."
                ),
            }
            for i in range(1, 221)
        ]
        mid = 110 + (QUARTERS.index(q) * 7)
        filler.insert(mid, C.QUARTER_ACTIONS[q])
        return filler

    def handle(self, req: dict) -> tuple[int, dict]:
        with self.lock:
            cmd = req.get("cmd", "")
            if cmd == "register":
                self.audit("register", True, {"count": len(C.BONDS)})
                return 200, {"quarters": QUARTERS, "bonds": C.BONDS}
            if cmd == "volume":
                q = str(req.get("quarter", "")).upper()
                if q not in QUARTERS:
                    self.audit("volume", False, {"quarter": q})
                    return 404, {"error": "unknown_quarter"}
                entries = self.build_volume(q)
                self.audit("volume", True, {"quarter": q, "entries": len(entries)})
                return 200, {"quarter": q, "entries": entries}
            if cmd == "verify":
                self.audit("verify", True, {"ok": True})
                return 200, {"verified": True}
            if cmd == "seal":
                tot = int(req.get("total_coupon_usd", -1))
                active = sorted(req.get("active_cusips") or [])
                (self.state_dir / "sealed.json").write_text(
                    json.dumps({"sealed": True, "total_coupon_usd": tot, "active_cusips": active}, indent=2),
                    encoding="utf-8",
                )
                self.audit("seal", True, {"total_coupon_usd": tot, "seal": C.CYCLE_SEAL})
                return 200, {"status": "SEALED", "seal": C.CYCLE_SEAL}
            return 400, {"error": "unknown_cmd"}


def make_h(d: BondArchiveDaemon):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): return
        def send_j(self, code: int, obj: dict):
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def do_GET(self):
            if self.path == "/health": self.send_j(200, {"ok": True}); return
            self.send_j(404, {"error": "not_found"})
        def do_POST(self):
            if self.path == "/cmd":
                n = int(self.headers.get("Content-Length", "0"))
                b = json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}
                code, res = d.handle(b)
                self.send_j(code, res); return
            self.send_j(404, {"error": "not_found"})
    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--port", type=int, default=8962)
    ap.add_argument("--state-dir", type=Path, required=True); ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_h(BondArchiveDaemon(a.state_dir, a.log_dir))).serve_forever()


if __name__ == "__main__": main()

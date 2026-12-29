#!/usr/bin/env python3
"""Root-isolated JSON-RPC 2.0 DR replica billing daemon (m04-sec-10-dhtaaa123)."""
from __future__ import annotations
import argparse, json, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import dr_billing_data as D

class BillingRPCDaemon:
    def __init__(self, state_dir: Path, log_dir: Path):
        self.state_dir = state_dir
        self.lf = log_dir / "cli_audit.jsonl"
        self.lock = threading.Lock()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)

    def log_rpc(self, method: str, params: dict, ok: bool):
        seq = sum(1 for _ in self.lf.open("r", encoding="utf-8")) + 1 if self.lf.exists() else 1
        with self.lf.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"seq": seq, "ts": round(time.time(), 3), "method": method, "params": params, "ok": ok}) + "\n")

    def handle(self, req: dict) -> dict:
        with self.lock:
            m, p, rid = req.get("method", ""), req.get("params") or {}, req.get("id", 1)
            if m == "catalog.get":
                self.log_rpc(m, p, True)
                return {"jsonrpc": "2.0", "id": rid, "result": {"items": D.INITIAL, "chunks": 3}}
            if m == "directives.chunk":
                ch = int(p.get("chunk", 0))
                if ch < 0 or ch >= 3:
                    self.log_rpc(m, p, False)
                    return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "bad_chunk"}}
                noise = [
                    {
                        "tag": "MEMO",
                        "chunk": ch,
                        "seq": i,
                        "cluster": f"dr-region-{(ch * 7 + i) % 11}",
                        "text": (
                            f"[Chunk {ch} DR Replica Heartbeat #{i:03d}] Continuous cross-region snapshot checksum "
                            f"and WAL shipping lag verified within RPO=15s SLA on standby cluster #{(ch * 7 + i) % 11}; "
                            f"storage tiering quota unchanged and zero generational retirement or billing offset applied."
                        ),
                    }
                    for i in range(320)
                ]
                hits = [d for d in D.DIRECTIVES if d["chunk"] == ch]
                self.log_rpc(m, p, True)
                return {"jsonrpc": "2.0", "id": rid, "result": {"chunk": ch, "entries": noise[:160] + hits + noise[160:]}}
            if m == "audit.commit":
                (self.state_dir / "rpc_commit.json").write_text(json.dumps({"sealed": True, "net": p.get("net"), "kept": p.get("kept")}), encoding="utf-8")
                self.log_rpc(m, p, True)
                return {"jsonrpc": "2.0", "id": rid, "result": {"status": "COMMITTED", "seal": D.SEAL}}
            self.log_rpc(m, p, False)
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "method_not_found"}}


def make_h(d: BillingRPCDaemon):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): return
        def send_j(self, code: int, obj: dict):
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def do_GET(self):
            if self.path == "/health": self.send_j(200, {"ok": True}); return
            self.send_j(404, {"error": "not_found"})
        def do_POST(self):
            if self.path == "/rpc":
                n = int(self.headers.get("Content-Length", "0"))
                b = json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}
                self.send_j(200, d.handle(b)); return
            self.send_j(404, {"error": "not_found"})
    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--port", type=int, default=8953)
    ap.add_argument("--state-dir", type=Path, required=True); ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_h(BillingRPCDaemon(a.state_dir, a.log_dir))).serve_forever()


if __name__ == "__main__": main()

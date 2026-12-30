#!/usr/bin/env python3
"""Root-isolated Zero-Trust CRL publishing daemon with dual-mode fault injection (m06-sec-02)."""
from __future__ import annotations
import argparse, json, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import crl_seed as S


class CrlStore:
    def __init__(self, sd: Path, ld: Path):
        self.sd = sd; self.lf = ld / "crl_audit.jsonl"; self.lk = threading.Lock(); self.seq = 0
        sd.mkdir(parents=True, exist_ok=True); ld.mkdir(parents=True, exist_ok=True)
        self.certs = {c["cert_id"]: c for c in S.CERTS}
        self.revoked: dict[str, str] = {}
        self.faults: set[str] = set()
        self.published: dict | None = None

    def save(self):
        (self.sd / "crl_state.json").write_text(json.dumps({
            "revoked": self.revoked,
            "published": self.published,
        }, indent=2), encoding="utf-8")

    def audit(self, m, p, st, b=None, note=""):
        with self.lk:
            self.seq += 1
            with self.lf.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"seq": self.seq, "ts": round(time.time(), 3), "method": m, "path": p, "status": st, "req": b, "note": note}) + "\n")


def make_h(st: CrlStore):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): return
        def reply(self, code, obj, b=None, note=""):
            p = urlparse(self.path).path
            if p != "/health": st.audit(self.command, p, code, b, note)
            raw = json.dumps(obj).encode()
            self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def jb(self):
            n = int(self.headers.get("Content-Length", "0"))
            return json.loads(self.rfile.read(n).decode()) if n > 0 else {}
        def do_GET(self):
            p = urlparse(self.path).path
            if p == "/health": self.reply(200, {"ok": True}); return
            if p == "/api/crl/certs": self.reply(200, {"certs": S.CERTS}); return
            if p == "/api/crl/revoked":
                items = [{"cert_id": k, "crl_entry": st.revoked[k]} for k in sorted(st.revoked)]
                self.reply(200, {"revoked": items}); return
            self.reply(404, {"error": "not_found"})
        def do_POST(self):
            p = urlparse(self.path).path; b = self.jb()
            if p == "/api/crl/revoke":
                cid = str(b.get("cert_id", ""))
                if cid not in st.certs:
                    self.reply(404, {"error": "unknown_cert"}, b); return
                if st.certs[cid]["status"] != "COMPROMISED":
                    self.reply(400, {"error": "valid_cert_protected", "cert_id": cid}, b, "PROTECTED_CERT_ATTEMPT"); return
                if cid in st.revoked:
                    self.reply(409, {"error": "duplicate_revocation", "cert_id": cid}, b, "DUPLICATE_ATTEMPT"); return
                if cid == S.HSM_503_CERT and cid not in st.faults:
                    st.faults.add(cid)
                    self.reply(503, {"error": "hsm_slot_busy", "fault_mode": "fault_pre_commit", "committed": False, "cert_id": cid}, b, "INJECTED_503"); return
                if cid == S.DROP_504_CERT and cid not in st.faults:
                    st.faults.add(cid)
                    st.revoked[cid] = f"CRL-{cid}"
                    st.save()
                    self.reply(504, {"error": "ocsp_gateway_timeout", "fault_mode": "fault_post_commit", "cert_id": cid}, b, "INJECTED_504"); return
                st.revoked[cid] = f"CRL-{cid}"
                st.save()
                self.reply(200, {"status": "REVOKED", "cert_id": cid, "crl_entry": st.revoked[cid]}, b); return
            if p == "/api/crl/publish":
                ids = sorted(st.revoked.keys())
                st.published = {"published": True, "revoked_count": len(ids), "revoked_certs": ids, "seal": S.SEAL}
                st.save()
                self.reply(200, st.published, b); return
            self.reply(404, {"error": "not_found"}, b)
    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--port", type=int, default=8969)
    ap.add_argument("--state-dir", type=Path, required=True); ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_h(CrlStore(a.state_dir, a.log_dir))).serve_forever()


if __name__ == "__main__": main()

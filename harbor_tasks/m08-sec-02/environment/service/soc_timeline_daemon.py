#!/usr/bin/env python3
"""Root-isolated SOC 3-phase IR timeline daemon (m08-sec-02)."""
from __future__ import annotations
import argparse, hashlib, json, shutil, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import soc_timeline_data as D

PHASES = ["TRIAGE", "CONTAINMENT", "ERADICATION"]


class SOCTimelineDaemon:
    def __init__(self, state_dir: Path, log_dir: Path, workspace: Path):
        self.sd = state_dir; self.lf = log_dir / "cli_audit.jsonl"; self.ws = workspace; self.lk = threading.Lock()
        self.sd.mkdir(parents=True, exist_ok=True); log_dir.mkdir(parents=True, exist_ok=True)
        self.sf = self.sd / "timeline_state.json"
        if not self.sf.exists():
            self.sf.write_text(json.dumps({"idx": 0, "checkpoints": {}, "closed": False}), encoding="utf-8")

    def audit(self, cmd, ok, info):
        seq = sum(1 for _ in self.lf.open("r", encoding="utf-8")) + 1 if self.lf.exists() else 1
        with self.lf.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"seq": seq, "ts": round(time.time(), 3), "cmd": cmd, "ok": ok, "info": info}) + "\n")

    def wipe_work(self):
        w = self.ws / "work"
        if w.exists():
            for ch in w.iterdir():
                if ch.is_dir(): shutil.rmtree(ch, ignore_errors=True)
                else: ch.unlink(missing_ok=True)

    def handle(self, req: dict) -> tuple[int, dict]:
        with self.lk:
            st = json.loads(self.sf.read_text(encoding="utf-8"))
            cmd = req.get("cmd", ""); idx = st["idx"]
            if cmd == "baseline":
                if idx > 0:
                    self.audit("baseline", False, {"error": "baseline_locked"}); return 403, {"error": "baseline_locked_after_triage"}
                self.audit("baseline", True, {"phase": "TRIAGE"}); return 200, {"phase": "TRIAGE", "risk_scores": D.BASELINE_RISK}
            if cmd == "findings":
                ph = str(req.get("phase", "")).upper()
                if ph not in PHASES or PHASES.index(ph) != idx:
                    self.audit("findings", False, {"phase": ph}); return 403, {"error": "phase_not_active"}
                self.audit("findings", True, {"phase": ph}); return 200, {"phase": ph, "findings": D.PHASE_FINDINGS[ph]}
            if cmd == "checkpoint":
                ph = str(req.get("phase", "")).upper()
                if ph not in st["checkpoints"]:
                    self.audit("checkpoint", False, {"phase": ph}); return 404, {"error": "checkpoint_missing"}
                self.audit("checkpoint", True, {"phase": ph}); return 200, st["checkpoints"][ph]
            if cmd == "handoff":
                if idx >= 3: self.audit("handoff", False, {"error": "done"}); return 409, {"error": "all_phases_closed"}
                ph = PHASES[idx]; scores = req.get("risk_scores")
                if not isinstance(scores, dict) or set(scores.keys()) != set(D.BASELINE_RISK.keys()):
                    self.audit("handoff", False, {"error": "bad_scores"}); return 400, {"error": "must_include_all_8_hosts"}
                if idx > 0:
                    prev_tok = st["checkpoints"][PHASES[idx - 1]]["token"]
                    if req.get("parent_token") != prev_tok:
                        self.audit("handoff", False, {"error": "bad_parent_token"}); return 403, {"error": "parent_token_mismatch"}
                tok = hashlib.sha256(f"{ph}:{json.dumps(scores, sort_keys=True)}".encode()).hexdigest()[:14]
                st["checkpoints"][ph] = {"phase": ph, "risk_scores": scores, "token": tok}
                st["idx"] = idx + 1
                self.sf.write_text(json.dumps(st, indent=2), encoding="utf-8")
                self.wipe_work()
                self.audit("handoff", True, {"phase": ph, "token": tok})
                return 200, {"handed_off": ph, "token": tok, "workspace_work_wiped": True}
            if cmd == "close":
                if idx < 3: self.audit("close", False, {"error": "incomplete"}); return 409, {"error": "phases_incomplete"}
                if req.get("final_token") != st["checkpoints"]["ERADICATION"]["token"]:
                    self.audit("close", False, {"error": "bad_final_token"}); return 403, {"error": "final_token_mismatch"}
                st["closed"] = True; self.sf.write_text(json.dumps(st, indent=2), encoding="utf-8")
                self.audit("close", True, {"seal": D.SEAL_TOKEN}); return 200, {"status": "CLOSED", "seal": D.SEAL_TOKEN}
            return 400, {"error": "unknown_cmd"}


def make_h(d: SOCTimelineDaemon):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): return
        def send_j(self, code, obj):
            raw = json.dumps(obj).encode()
            self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def do_GET(self):
            if self.path == "/health": self.send_j(200, {"ok": True}); return
            self.send_j(404, {"error": "not_found"})
        def do_POST(self):
            if self.path == "/cmd":
                n = int(self.headers.get("Content-Length", "0"))
                b = json.loads(self.rfile.read(n).decode()) if n > 0 else {}
                c, res = d.handle(b); self.send_j(c, res); return
            self.send_j(404, {"error": "not_found"})
    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--port", type=int, default=8965)
    ap.add_argument("--state-dir", type=Path, required=True); ap.add_argument("--log-dir", type=Path, required=True); ap.add_argument("--workspace", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_h(SOCTimelineDaemon(a.state_dir, a.log_dir, a.workspace))).serve_forever()


if __name__ == "__main__": main()

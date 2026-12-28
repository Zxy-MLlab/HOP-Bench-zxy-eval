#!/usr/bin/env python3
"""Root-isolated Git clinical signoff daemon (m01-med-13-fyzev)."""
from __future__ import annotations
import argparse, json, subprocess, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

class SignoffDaemon:
    def __init__(self, state_dir: Path, log_dir: Path, workspace: Path):
        self.state_dir = state_dir
        self.log_dir = log_dir
        self.workspace = workspace
        self.lock = threading.Lock()
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.lf = self.log_dir / "cli_audit.jsonl"

    def log_evt(self, cmd: str, ok: bool, detail: dict):
        seq = sum(1 for _ in self.lf.open("r", encoding="utf-8")) + 1 if self.lf.exists() else 1
        with self.lf.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"seq": seq, "ts": round(time.time(), 3), "cmd": cmd, "ok": ok, "detail": detail}) + "\n")

    def load_st(self):
        return json.loads((self.state_dir / "state.json").read_text(encoding="utf-8"))

    def save_st(self, d: dict):
        (self.state_dir / "state.json").write_text(json.dumps(d, indent=2), encoding="utf-8")

    def commit_repo(self, msg: str, st: dict):
        repo = self.workspace / "work/signoff_repo"
        (repo / "packets.json").write_text(json.dumps(st, indent=2) + "\n", encoding="utf-8")
        subprocess.run(["git", "add", "packets.json"], cwd=str(repo), check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["git", "commit", "-m", msg], cwd=str(repo), check=True, stdout=subprocess.DEVNULL)

    def handle_cmd(self, cmd: str) -> tuple[int, dict]:
        with self.lock:
            st = self.load_st()
            st["steps"] += 1
            if st["steps"] > st["budget"]:
                self.save_st(st)
                self.log_evt(cmd, False, {"error": "budget_exhausted"})
                return 429, {"error": "budget_exhausted"}

            if cmd == "status":
                self.save_st(st)
                self.log_evt("status", True, {"round": st["round"], "remaining": st["remaining"]})
                return 200, {
                    "round": st["round"],
                    "remaining": st["remaining"],
                    "converged": all(v == 0 for v in st["remaining"].values()),
                    "steps_left": st["budget"] - st["steps"],
                }
            if cmd == "advance-round":
                if all(v == 0 for v in st["remaining"].values()):
                    st["overshoot"] += 1
                    self.save_st(st)
                    self.log_evt("advance-round", False, {"error": "already_converged_overshoot"})
                    return 409, {"error": "already_converged_overshoot", "overshoot": st["overshoot"]}
                st["round"] += 1
                for k in list(st["remaining"]):
                    if st["remaining"][k] > 0:
                        st["remaining"][k] -= 1
                self.save_st(st)
                self.commit_repo(f"round {st['round']}: collect board signatures", st)
                conv = all(v == 0 for v in st["remaining"].values())
                self.log_evt("advance-round", True, {"round": st["round"], "converged": conv})
                return 200, {"round": st["round"], "remaining": st["remaining"], "converged": conv}
            if cmd == "verify-convergence":
                conv = all(v == 0 for v in st["remaining"].values())
                self.save_st(st)
                self.log_evt("verify-convergence", conv, {"converged": conv, "round": st["round"]})
                return 200, {"converged": conv, "round": st["round"]}
            if cmd == "seal-docket":
                if not all(v == 0 for v in st["remaining"].values()):
                    self.save_st(st)
                    self.log_evt("seal-docket", False, {"error": "premature_seal"})
                    return 409, {"error": "premature_seal"}
                st["closed"] = True
                self.save_st(st)
                self.commit_repo("seal: close clinical signoff docket", st)
                self.log_evt("seal-docket", True, {"seal": "MED-GIT-SEAL-13"})
                return 200, {"status": "SEALED", "seal": "MED-GIT-SEAL-13", "rounds_taken": st["round"]}
            return 400, {"error": "unknown_cmd"}


def make_handler(daemon: SignoffDaemon):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): return
        def send_j(self, code: int, obj: dict):
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        def do_GET(self):
            if self.path == "/health":
                self.send_j(200, {"ok": True}); return
            self.send_j(404, {"error": "not_found"})
        def do_POST(self):
            if self.path == "/cmd":
                n = int(self.headers.get("Content-Length", "0"))
                b = json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}
                code, res = daemon.handle_cmd(b.get("cmd", ""))
                self.send_j(code, res); return
            self.send_j(404, {"error": "not_found"})
    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8951)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_handler(SignoffDaemon(a.state_dir, a.log_dir, a.workspace))).serve_forever()


if __name__ == "__main__":
    main()

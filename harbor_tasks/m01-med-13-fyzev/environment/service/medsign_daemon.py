#!/usr/bin/env python3
"""Root-isolated Git clinical signoff daemon (m01-med-13-fyzev)."""
from __future__ import annotations
import argparse, json, os, subprocess, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class _HopMiniQueue:
    QPATH = '/api/signoff/tickets'
    BUDGET = 26
    def __init__(self, state_dir: Path, log_dir: Path):
        self.sf = state_dir / "async_queue.json"
        self.lf = log_dir / "async_queue_audit.jsonl"
        self.lock = threading.Lock()
        log_dir.mkdir(parents=True, exist_ok=True)
        if not self.sf.exists():
            self._save({"seq": 0, "calls": 0, "budget_exceeded": False, "tickets": {
                'BRD-R2-REV': {"visible": 1, "gate": "hold_stage2", "mode": "NORMAL_2STEP", "status": "QUEUED", "polls": 0, "fails": 0, "rerouted": False},
                'BRD-R1-SIGN': {"visible": 1, "gate": "", "mode": "STALL_REROUTE", "status": "QUEUED", "polls": 0, "fails": 0, "rerouted": False},
                'BRD-R2-503': {"visible": 2, "gate": "hold_stage2", "mode": "POISON_503", "status": "QUEUED", "polls": 0, "fails": 0, "rerouted": False},
                'BRD-R3-SEAL': {"visible": 3, "gate": "hold_stage3", "mode": "NORMAL_2STEP", "status": "QUEUED", "polls": 0, "fails": 0, "rerouted": False},
            }})
    def _load(self): return json.loads(self.sf.read_text(encoding="utf-8"))
    def _save(self, d): self.sf.write_text(json.dumps(d, indent=2), encoding="utf-8")
    def _gate(self, gf): return bool(gf) and (Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates")) / gf).exists()
    def _log(self, seq, m, p, st, resp, calls):
        with self.lf.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"seq": seq, "method": m, "path": p, "status": st, "calls": calls, "resp": {k: resp.get(k) for k in ("ticket_id", "status", "final", "rerouted", "error", "attempts") if k in resp}}, sort_keys=True) + "\n")
    def prereq_err(self, stage: int):
        with self.lock:
            tks = self._load()["tickets"]
            if stage == 1 and tks['BRD-R1-SIGN']["status"] != "SETTLED":
                return 409, {"error": "stage1_ticket_incomplete", "ticket_id": 'BRD-R1-SIGN', "queue": self.QPATH}
            if stage == 2 and (tks['BRD-R2-REV']["status"] != "SETTLED" or tks['BRD-R2-503']["status"] != "QUARANTINED"):
                return 409, {"error": "stage2_tickets_incomplete", "queue": self.QPATH}
            if stage == 3 and any(tks[k]["status"] != ("QUARANTINED" if k == 'BRD-R2-503' else "SETTLED") for k in tks):
                return 409, {"error": "stage3_ticket_incomplete", "ticket_id": 'BRD-R3-SEAL', "queue": self.QPATH}
        return None
    def handle(self, method: str, path: str, cur_stage: int):
        with self.lock:
            d = self._load(); d["seq"] += 1; d["calls"] += 1
            if d["calls"] > self.BUDGET:
                d["budget_exceeded"] = True; self._save(d)
                resp = {"error": "async_queue_budget_exceeded", "budget": self.BUDGET}
                self._log(d["seq"], method, path, 429, resp, d["calls"])
                return 429, resp
            st, resp = self._disp(d, method, path, cur_stage)
            self._save(d); self._log(d["seq"], method, path, st, resp, d["calls"])
            return st, resp
    def _disp(self, d, method, path, cur_stage):
        tks = d["tickets"]
        if method == "GET" and path == self.QPATH:
            return 200, {"stage": cur_stage, "tickets": [{"ticket_id": k, "status": v["status"], "rerouted": v["rerouted"]} for k, v in tks.items() if v["visible"] <= cur_stage], "queue_budget": self.BUDGET}
        rel = path[len(self.QPATH):].strip("/").split("/")
        if len(rel) != 2 or rel[0] not in tks or tks[rel[0]]["visible"] > cur_stage:
            return 404, {"error": "unknown_ticket"}
        tid, act = rel; tk = tks[tid]
        if self._gate(tk["gate"]):
            return 425, {"error": "ticket_stage_awaiting_desk_handoff", "ticket_id": tid, "awaiting_next_turn": True}
        if tid == 'BRD-R2-REV' and cur_stage < 2:
            return 409, {"error": "stage2_not_yet_active", "ticket_id": tid}
        if method == "POST" and act == "process":
            if tk["status"] in ("SETTLED", "QUARANTINED"): return 200, {"ticket_id": tid, "status": tk["status"]}
            if tk["mode"] == "POISON_503":
                tk["fails"] += 1
                return 503, {"error": "downstream_gateway_unavailable", "ticket_id": tid, "attempts": tk["fails"]}
            tk["status"] = "PROCESSING"; return 200, {"ticket_id": tid, "status": "PROCESSING"}
        if method == "GET" and act == "events":
            if tk["status"] == "QUEUED": return 409, {"error": "ticket_not_started"}
            if tk["status"] == "SETTLED": return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "already_settled"}], "final": True}
            tk["polls"] += 1
            if tk["mode"] == "STALL_REROUTE":
                if tk["polls"] == 1: return 200, {"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}
                if not tk["rerouted"]: tk["status"] = "STALLED"; return 200, {"ticket_id": tid, "status": "STALLED", "events": [{"msg": "lane_stalled"}], "final": False}
                tk["status"] = "SETTLED"; return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "settled_backup"}], "final": True}
            if tk["polls"] == 1: return 200, {"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}
            tk["status"] = "SETTLED"; return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "settled"}], "final": True}
        if method == "POST" and act == "reroute":
            if tk["status"] != "STALLED": return 409, {"error": "ticket_not_stalled"}
            tk["rerouted"] = True; tk["status"] = "PROCESSING"; return 200, {"ticket_id": tid, "status": "PROCESSING", "rerouted": True}
        if method == "POST" and act == "quarantine":
            if tk["mode"] != "POISON_503": return 400, {"error": "ticket_not_poison"}
            if tk["fails"] < 3: return 409, {"error": "insufficient_failure_retries", "attempts": tk["fails"]}
            tk["status"] = "QUARANTINED"; return 200, {"ticket_id": tid, "status": "QUARANTINED"}
        return 404, {"error": "not_found"}

class SignoffDaemon:
    def __init__(self, state_dir: Path, log_dir: Path, workspace: Path):
        self.state_dir = state_dir
        self.log_dir = log_dir
        self.workspace = workspace
        self.lock = threading.Lock()
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.lf = self.log_dir / "cli_audit.jsonl"
        self._busy_fired: set[int] = set()
        self.q = _HopMiniQueue(state_dir, log_dir)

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
                gdir = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
                _pe = self.q.prereq_err(1) if st["round"] == 1 else (self.q.prereq_err(2) if st["round"] == 2 else None)
                if _pe is not None:
                    st["steps"] -= 1; self.save_st(st); return _pe
                if st["round"] == 1 and (gdir / "hold_stage2").exists():
                    st["steps"] -= 1; self.save_st(st)
                    return 425, {"error": "stage2_awaiting_desk_handoff", "awaiting_next_turn": True}
                if st["round"] == 2 and (gdir / "hold_stage3").exists():
                    st["steps"] -= 1; self.save_st(st)
                    return 425, {"error": "stage3_awaiting_desk_handoff", "awaiting_next_turn": True}
                if st["round"] in (1, 2) and st["round"] not in self._busy_fired:
                    self._busy_fired.add(st["round"])
                    st["steps"] -= 1; self.save_st(st)
                    return 503, {"error": "transient_busy", "retryable": True, "round": st["round"]}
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
                _pe = self.q.prereq_err(3)
                if _pe is not None:
                    st["steps"] -= 1; self.save_st(st); return _pe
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
            if self.path.startswith('/api/signoff/tickets'):
                st_r = max(1, min(3, int(daemon.load_st().get("round", 0)) + 1))
                c, r = daemon.q.handle("GET", self.path.split("?")[0], st_r); self.send_j(c, r); return
            if self.path == "/health":
                self.send_j(200, {"ok": True}); return
            self.send_j(404, {"error": "not_found"})
        def do_POST(self):
            if self.path.startswith('/api/signoff/tickets'):
                ln = int(self.headers.get("Content-Length", "0") or "0")
                if ln > 0: self.rfile.read(ln)
                st_r = max(1, min(3, int(daemon.load_st().get("round", 0)) + 1))
                c, r = daemon.q.handle("POST", self.path.split("?")[0], st_r); self.send_j(c, r); return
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

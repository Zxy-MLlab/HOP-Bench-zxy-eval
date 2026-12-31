#!/usr/bin/env python3
"""Root-isolated SQLite cold-chain freezer daemon (m01-med-14-kindness-7)."""
from __future__ import annotations
import argparse, json, os, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class _HopMiniQueue:
    QPATH = '/api/freezer/jobs'
    BUDGET = 26
    def __init__(self, state_dir: Path, log_dir: Path):
        self.sf = state_dir / "async_queue.json"
        self.lf = log_dir / "async_queue_audit.jsonl"
        self.lock = threading.Lock()
        log_dir.mkdir(parents=True, exist_ok=True)
        if not self.sf.exists():
            self._save({"seq": 0, "calls": 0, "budget_exceeded": False, "tickets": {
                'THM-S2-MON': {"visible": 1, "gate": "hold_stage2", "mode": "NORMAL_2STEP", "status": "QUEUED", "polls": 0, "fails": 0, "rerouted": False},
                'THM-S1-CAL': {"visible": 1, "gate": "", "mode": "STALL_REROUTE", "status": "QUEUED", "polls": 0, "fails": 0, "rerouted": False},
                'THM-S2-503': {"visible": 2, "gate": "hold_stage2", "mode": "POISON_503", "status": "QUEUED", "polls": 0, "fails": 0, "rerouted": False},
                'THM-S3-LCK': {"visible": 3, "gate": "hold_stage3", "mode": "NORMAL_2STEP", "status": "QUEUED", "polls": 0, "fails": 0, "rerouted": False},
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
            if stage == 1 and tks['THM-S1-CAL']["status"] != "SETTLED":
                return 409, {"error": "stage1_ticket_incomplete", "ticket_id": 'THM-S1-CAL', "queue": self.QPATH}
            if stage == 2 and (tks['THM-S2-MON']["status"] != "SETTLED" or tks['THM-S2-503']["status"] != "QUARANTINED"):
                return 409, {"error": "stage2_tickets_incomplete", "queue": self.QPATH}
            if stage == 3 and any(tks[k]["status"] != ("QUARANTINED" if k == 'THM-S2-503' else "SETTLED") for k in tks):
                return 409, {"error": "stage3_ticket_incomplete", "ticket_id": 'THM-S3-LCK', "queue": self.QPATH}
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
        if tid == 'THM-S2-MON' and cur_stage < 2:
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

class FreezerDaemon:
    def __init__(self, state_dir: Path, log_dir: Path):
        self.db = state_dir / "freezer.db"
        self.lf = log_dir / "cli_audit.jsonl"
        self.lock = threading.Lock()
        self._busy_fired: set[int] = set()
        self.q = _HopMiniQueue(state_dir, log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)

    def audit(self, action: str, ok: bool, info: dict):
        seq = sum(1 for _ in self.lf.open("r", encoding="utf-8")) + 1 if self.lf.exists() else 1
        with self.lf.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"seq": seq, "ts": round(time.time(), 3), "action": action, "ok": ok, "info": info}) + "\n")

    def dispatch(self, act: str, rack: str = "", delta: int = 0) -> tuple[int, dict]:
        with self.lock, sqlite3.connect(self.db) as c:
            step = int(c.execute("SELECT v FROM meta WHERE k='step'").fetchone()[0]) + 1
            budget = int(c.execute("SELECT v FROM meta WHERE k='budget'").fetchone()[0])
            c.execute("UPDATE meta SET v=? WHERE k='step'", (str(step),)); c.commit()
            if step > budget:
                self.audit(act, False, {"error": "budget_exceeded"})
                return 429, {"error": "budget_exceeded"}

            if act == "inspect":
                rows = [{"rack_id": r[0], "capacity": r[1], "allocated": r[2], "target": r[3], "deficit": r[3] - r[2]}
                        for r in c.execute("SELECT rack_id, capacity, allocated, target FROM racks ORDER BY rack_id").fetchall()]
                self.audit("inspect", True, {"total_deficit": sum(r["deficit"] for r in rows)})
                return 200, {"racks": rows, "total_deficit": sum(r["deficit"] for r in rows)}

            if act == "allocate":
                gdir = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
                done_racks = c.execute("SELECT COUNT(*) FROM racks WHERE allocated = target").fetchone()[0]
                _pe = self.q.prereq_err(1) if done_racks >= 1 else None
                if _pe is not None:
                    c.execute("UPDATE meta SET v=? WHERE k='step'", (str(step - 1),)); c.commit(); return _pe
                if done_racks >= 1 and (gdir / "hold_stage2").exists():
                    c.execute("UPDATE meta SET v=? WHERE k='step'", (str(step - 1),)); c.commit()
                    return 425, {"error": "stage2_awaiting_desk_handoff", "awaiting_next_turn": True}
                if done_racks >= 1 and 2 not in self._busy_fired:
                    self._busy_fired.add(2)
                    c.execute("UPDATE meta SET v=? WHERE k='step'", (str(step - 1),)); c.commit()
                    return 503, {"error": "transient_busy", "retryable": True, "stage": 2}
                row = c.execute("SELECT allocated, target FROM racks WHERE rack_id=?", (rack,)).fetchone()
                if not row:
                    self.audit("allocate", False, {"error": "unknown_rack"})
                    return 404, {"error": "unknown_rack"}
                cur, tgt = row
                if delta <= 0 or delta > 15:
                    self.audit("allocate", False, {"error": "max_batch_delta_is_15"})
                    return 400, {"error": "max_batch_delta_is_15"}
                if cur + delta > tgt:
                    ov = int(c.execute("SELECT v FROM meta WHERE k='overshoot'").fetchone()[0]) + 1
                    c.execute("UPDATE meta SET v=? WHERE k='overshoot'", (str(ov),)); c.commit()
                    self.audit("allocate", False, {"error": "rack_overshoot", "rack": rack})
                    return 409, {"error": "rack_overshoot"}
                c.execute("UPDATE racks SET allocated=? WHERE rack_id=?", (cur + delta, rack)); c.commit()
                rem = sum(r[1] - r[0] for r in c.execute("SELECT allocated, target FROM racks").fetchall())
                self.audit("allocate", True, {"rack": rack, "new_allocated": cur + delta, "total_deficit": rem})
                return 200, {"rack": rack, "allocated": cur + delta, "target": tgt, "total_deficit": rem}

            if act == "lock":
                _pe = self.q.prereq_err(3)
                if _pe is not None:
                    c.execute("UPDATE meta SET v=? WHERE k='step'", (str(step - 1),)); c.commit(); return _pe
                gdir = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
                if (gdir / "hold_stage3").exists():
                    c.execute("UPDATE meta SET v=? WHERE k='step'", (str(step - 1),)); c.commit()
                    return 425, {"error": "stage3_awaiting_desk_handoff", "awaiting_next_turn": True}
                if 3 not in self._busy_fired:
                    self._busy_fired.add(3)
                    c.execute("UPDATE meta SET v=? WHERE k='step'", (str(step - 1),)); c.commit()
                    return 503, {"error": "transient_busy", "retryable": True, "stage": 3}
                rem = sum(r[1] - r[0] for r in c.execute("SELECT allocated, target FROM racks").fetchall())
                if rem != 0:
                    self.audit("lock", False, {"error": "unconverged_deficit", "deficit": rem})
                    return 409, {"error": "unconverged_deficit"}
                c.execute("UPDATE meta SET v='1' WHERE k='locked'"); c.commit()
                self.audit("lock", True, {"lock_code": "COLD-SQL-14"})
                return 200, {"status": "LOCKED", "lock_code": "COLD-SQL-14"}
            return 400, {"error": "unknown_action"}


def make_h(d: FreezerDaemon):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): return
        def send_j(self, code: int, obj: dict):
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def do_GET(self):
            if self.path.startswith('/api/freezer/jobs'):
                with sqlite3.connect(d.db) as _c:
                    _dr = _c.execute("SELECT COUNT(*) FROM racks WHERE allocated = target").fetchone()[0]
                st_r = 1 if _dr < 1 else (2 if _dr < 3 else 3)
                c, r = d.q.handle("GET", self.path.split("?")[0], st_r); self.send_j(c, r); return
            if self.path == "/health": self.send_j(200, {"ok": True}); return
            self.send_j(404, {"error": "not_found"})
        def do_POST(self):
            if self.path.startswith('/api/freezer/jobs'):
                ln = int(self.headers.get("Content-Length", "0") or "0")
                if ln > 0: self.rfile.read(ln)
                with sqlite3.connect(d.db) as _c:
                    _dr = _c.execute("SELECT COUNT(*) FROM racks WHERE allocated = target").fetchone()[0]
                st_r = 1 if _dr < 1 else (2 if _dr < 3 else 3)
                c, r = d.q.handle("POST", self.path.split("?")[0], st_r); self.send_j(c, r); return
            if self.path == "/cmd":
                n = int(self.headers.get("Content-Length", "0"))
                b = json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}
                code, res = d.dispatch(b.get("act", ""), b.get("rack", ""), int(b.get("delta", 0)))
                self.send_j(code, res); return
            self.send_j(404, {"error": "not_found"})
    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--port", type=int, default=8952)
    ap.add_argument("--state-dir", type=Path, required=True); ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_h(FreezerDaemon(a.state_dir, a.log_dir))).serve_forever()


if __name__ == "__main__": main()

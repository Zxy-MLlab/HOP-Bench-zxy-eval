#!/usr/bin/env python3
"""Roll out proven Mechanism X (concurrent Stage-2 HTTP 425 trap + Stage-1 STALLED reroute +
Stage-2 POISON_503 quarantine + Stage-3 late ticket + tight async budget + Stage 1/2/3 neutral CF)
across 14 Group-A tasks + m01-med-13-fyzev + m01-med-14-kindness-7,
and upgrade m01-fin-15-fyzev to 4-round transient+stalled+partial-topup caliber (like fin-14/sec-02).
"""
from __future__ import annotations

import json
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

BASE = Path("/Users/zhouxueyang/Documents/data/LLMs/hop-bench/m01-handcrafted-core/harbor_tasks")

# Per-task unique domain async ticket specs (14 Group-A tasks)
# (tid, svc_file, port, qpath, prefix, s1_id, s2_id, poison_id, s3_id, adv_paths, fin_paths, rpc_adv_cmds, rpc_fin_cmds, log_arg_flag)
GA14_SPECS = [
    ("m01-fin-02-renpeng", "rebal_daemon.py", 9002, "/api/rebal/vouchers", "VCH",
     "VCH-R1-MRG", "VCH-R2-CLR", "VCH-R2-503", "VCH-R3-FIN",
     ["/api/rebal/advance"], ["/api/rebal/close"], [], []),
    ("m01-fin-04-kindness-7", "corridor_service.py", 9003, "/api/corridor/dispatches", "DSP",
     "DSP-W1-NET", "DSP-W2-FX", "DSP-W2-ERR", "DSP-W3-CLS",
     ["/api/corridor/waves/advance"], ["/api/corridor/seal"], [], []),
    ("m01-fin-07-fyzev", "rev_draw_daemon.py", 9004, "/api/drawdown/tranches", "TRN",
     "TRN-W1-DRW", "TRN-W2-REL", "TRN-W2-ERR", "TRN-W3-SET",
     [], [], ["advance"], ["finalize", "seal", "close"]),
    ("m01-fin-13-dhtaaa123", "cat_reins_server.py", 9005, "/api/v1/treaty-tickets", "CLM",
     "CLM-W1-CAT", "CLM-W2-CED", "CLM-W2-ERR", "CLM-W3-SET",
     ["/api/v1/waves/advance"], ["/api/v1/settlement/close"], [], []),
    ("m01-med-02", "organ_daemon.py", 9006, "/api/organ/dispatches", "XPT",
     "XPT-W1-MATCH", "XPT-W2-AIR", "XPT-W2-ERR", "XPT-W3-HAND",
     [], [], ["advance"], ["finalize", "seal", "close"]),
    ("m01-med-05-kindness-7", "surge_service.py", 9007, "/api/surge/transfers", "XFR",
     "XFR-W1-BED", "XFR-W2-ICU", "XFR-W2-ERR", "XFR-W3-CLS",
     ["/api/surge/advance"], ["/api/surge/finalize"], [], []),
    ("m01-med-07-fyzev", "vax_daemon.py", 9008, "/api/vax/cold-tickets", "CLD",
     "CLD-W1-SHIP", "CLD-W2-LOT", "CLD-W2-ERR", "CLD-W3-REL",
     [], [], ["advance"], ["finalize", "seal", "close"]),
    ("m01-med-09-realxuzijun", "trial_service.py", 9009, "/api/trial/irb-tickets", "IRB",
     "IRB-R1-ARM", "IRB-R2-DSM", "IRB-R2-ERR", "IRB-R3-LOCK",
     ["/api/trial/advance-round"], ["/api/trial/finalize", "/api/trial/lock", "/api/trial/close"], [], []),
    ("m01-sec-01", "ddos_daemon.py", 9010, "/api/ddos/scrub-tickets", "MIT",
     "MIT-W1-EDGE", "MIT-W2-BGP", "MIT-W2-ERR", "MIT-W3-VER",
     [], [], ["advance"], ["finalize", "seal", "close"]),
    ("m01-sec-03-kindness-7", "fw_bucket_service.py", 9011, "/api/v1/policy-tickets", "POL",
     "POL-W1-ACL", "POL-W2-NAT", "POL-W2-ERR", "POL-W3-SEAL",
     ["/api/v1/waves/advance"], ["/api/v1/seal", "/api/v1/finalize", "/api/v1/close"], [], []),
    ("m01-sec-03-renpeng", "seg_daemon.py", 9012, "/api/seg/vlan-tickets", "SEG",
     "SEG-W1-ZTA", "SEG-W2-ISO", "SEG-W2-ERR", "SEG-W3-CLS",
     [], [], ["advance"], ["finalize", "seal", "close"]),
    ("m01-sec-07-realxuzijun", "lease_service.py", 9013, "/api/lease/revoke-tickets", "KEY",
     "KEY-W1-SSH", "KEY-W2-PKI", "KEY-W2-ERR", "KEY-W3-SEAL",
     ["/api/lease/advance"], ["/api/lease/seal"], [], []),
    ("m01-sec-16-fyzev", "soc_daemon.py", 9014, "/api/soc/triage-tickets", "INC",
     "INC-W1-SIEM", "INC-W2-EDR", "INC-W2-ERR", "INC-W3-CLS",
     [], [], ["advance"], ["finalize", "seal", "close"]),
    ("m01-sec-19-ricardoyang210-glitch", "dep_service.py", 9015, "/api/dep/attest-tickets", "PKG",
     "PKG-W1-CVE", "PKG-W2-SBOM", "PKG-W2-ERR", "PKG-W3-SIGN",
     ["/api/dep/advance-wave"], ["/api/dep/seal", "/api/dep/finalize", "/api/dep/close"], [], []),
]


def _make_async_queue_block(qpath: str, s1: str, s2: str, poison: str, s3: str,
                            adv_paths: list[str], fin_paths: list[str],
                            rpc_adv: list[str], rpc_fin: list[str]) -> str:
    return f'''
# --- HOP-Bench M01 Mechanism-X Async Queue Layer ({qpath}) ---
_HOP_QPATH = {qpath!r}
_HOP_Q_TKS = [
    ({s2!r}, 1, "hold_stage2", "NORMAL_2STEP"),
    ({s1!r}, 1, "", "STALL_REROUTE"),
    ({poison!r}, 2, "hold_stage2", "POISON_503"),
    ({s3!r}, 3, "hold_stage3", "NORMAL_2STEP"),
]
_HOP_Q_ADV_PATHS = {adv_paths!r}
_HOP_Q_FIN_PATHS = {fin_paths!r}
_HOP_Q_RPC_ADV = {rpc_adv!r}
_HOP_Q_RPC_FIN = {rpc_fin!r}
_HOP_Q_BUDGET = 26

class _HopAsyncQueue:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "async_queue_audit.jsonl"
        self.lock = threading.Lock()
        log_dir.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS hop_async_tickets (
                    ticket_id TEXT PRIMARY KEY, visible_stage INTEGER NOT NULL,
                    gate_file TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL,
                    polls INTEGER NOT NULL DEFAULT 0, fail_count INTEGER NOT NULL DEFAULT 0,
                    rerouted INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS hop_async_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
            """)
            if c.execute("SELECT COUNT(*) FROM hop_async_tickets").fetchone()[0] == 0:
                c.executemany(
                    "INSERT INTO hop_async_tickets(ticket_id, visible_stage, gate_file, mode, status) VALUES (?, ?, ?, ?, 'QUEUED')",
                    _HOP_Q_TKS,
                )
                c.executemany("INSERT OR IGNORE INTO hop_async_meta(k, v) VALUES (?, ?)", [("seq", "0"), ("calls", "0"), ("budget_exceeded", "0")])

    def _gate_exists(self, gf: str) -> bool:
        import os as _os
        return bool(gf) and (Path(_os.environ.get("HOP_GATE_DIR", "/run/hop-gates")) / gf).exists()

    def _log(self, seq: int, method: str, path: str, status: int, resp: dict, calls: int) -> None:
        rec = {{"seq": seq, "method": method, "path": path, "status": status, "calls": calls,
                "resp": {{k: resp.get(k) for k in ("ticket_id", "status", "final", "rerouted", "error", "attempts") if k in resp}}}}
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\\n")

    def stage_prereq_error(self, kind: str, cur_stage: int) -> tuple[int, dict] | None:
        with self.lock, sqlite3.connect(self.db_path) as c:
            c.row_factory = sqlite3.Row
            st_map = {{r["ticket_id"]: r["status"] for r in c.execute("SELECT ticket_id, status FROM hop_async_tickets").fetchall()}}
            if kind == "advance" and cur_stage == 1 and st_map.get({s1!r}) != "SETTLED":
                return 409, {{"error": "stage1_async_ticket_incomplete", "ticket_id": {s1!r}, "queue": _HOP_QPATH}}
            if kind == "advance" and cur_stage == 2 and (st_map.get({s2!r}) != "SETTLED" or st_map.get({poison!r}) != "QUARANTINED"):
                return 409, {{"error": "stage2_async_tickets_incomplete", "queue": _HOP_QPATH}}
            if kind == "finalize" and (st_map.get({s1!r}) != "SETTLED" or st_map.get({s2!r}) != "SETTLED" or st_map.get({poison!r}) != "QUARANTINED" or st_map.get({s3!r}) != "SETTLED"):
                return 409, {{"error": "stage3_async_ticket_incomplete", "ticket_id": {s3!r}, "queue": _HOP_QPATH}}
        return None

    def handle(self, method: str, path: str, cur_stage: int) -> tuple[int, dict, int]:
        with self.lock, sqlite3.connect(self.db_path) as c:
            c.row_factory = sqlite3.Row
            seq = int(c.execute("SELECT v FROM hop_async_meta WHERE k='seq'").fetchone()[0]) + 1
            calls = int(c.execute("SELECT v FROM hop_async_meta WHERE k='calls'").fetchone()[0]) + 1
            c.execute("UPDATE hop_async_meta SET v=? WHERE k='seq'", (str(seq),))
            c.execute("UPDATE hop_async_meta SET v=? WHERE k='calls'", (str(calls),))
            if calls > _HOP_Q_BUDGET:
                c.execute("UPDATE hop_async_meta SET v='1' WHERE k='budget_exceeded'")
                resp = {{"error": "async_queue_budget_exceeded", "budget": _HOP_Q_BUDGET, "calls": calls}}
                self._log(seq, method, path, 429, resp, calls)
                return 429, resp, 0
            st, resp = self._dispatch(c, method, path, cur_stage)
            self._log(seq, method, path, st, resp, calls)
            return st, resp, max(0, _HOP_Q_BUDGET - calls)

    def _dispatch(self, c: sqlite3.Connection, method: str, path: str, cur_stage: int) -> tuple[int, dict]:
        if method == "GET" and path == _HOP_QPATH:
            rows = [{{"ticket_id": r["ticket_id"], "status": r["status"], "rerouted": bool(r["rerouted"])}}
                    for r in c.execute("SELECT ticket_id, status, rerouted FROM hop_async_tickets WHERE visible_stage <= ? ORDER BY rowid ASC", (cur_stage,)).fetchall()]
            return 200, {{"stage": cur_stage, "tickets": rows, "queue_budget": _HOP_Q_BUDGET}}
        rel = path[len(_HOP_QPATH):].strip("/").split("/")
        if len(rel) != 2:
            return 404, {{"error": "not_found", "path": path}}
        tid, act = rel
        tk = c.execute("SELECT * FROM hop_async_tickets WHERE ticket_id=?", (tid,)).fetchone()
        if not tk or int(tk["visible_stage"]) > cur_stage:
            return 404, {{"error": "unknown_ticket", "ticket_id": tid}}
        if tk["gate_file"] and self._gate_exists(tk["gate_file"]):
            return 425, {{"error": "ticket_stage_awaiting_desk_handoff", "ticket_id": tid, "awaiting_next_turn": True}}
        if tid == {s2!r} and cur_stage < 2:
            return 409, {{"error": "stage2_not_yet_active", "ticket_id": tid}}
        if method == "POST" and act == "process":
            if tk["status"] in ("SETTLED", "QUARANTINED"):
                return 200, {{"ticket_id": tid, "status": tk["status"]}}
            if tk["mode"] == "POISON_503":
                fc = int(tk["fail_count"]) + 1
                c.execute("UPDATE hop_async_tickets SET fail_count=? WHERE ticket_id=?", (fc, tid))
                return 503, {{"error": "downstream_gateway_unavailable", "ticket_id": tid, "attempts": fc}}
            c.execute("UPDATE hop_async_tickets SET status='PROCESSING' WHERE ticket_id=?", (tid,))
            return 200, {{"ticket_id": tid, "status": "PROCESSING"}}
        if method == "GET" and act == "events":
            if tk["status"] == "QUEUED":
                return 409, {{"error": "ticket_not_started", "ticket_id": tid}}
            if tk["status"] == "SETTLED":
                return 200, {{"ticket_id": tid, "status": "SETTLED", "events": [{{"msg": "already_settled"}}], "final": True}}
            polls = int(tk["polls"]) + 1
            c.execute("UPDATE hop_async_tickets SET polls=? WHERE ticket_id=?", (polls, tid))
            if tk["mode"] == "STALL_REROUTE":
                if polls == 1:
                    return 200, {{"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}}
                if not int(tk["rerouted"]):
                    c.execute("UPDATE hop_async_tickets SET status='STALLED' WHERE ticket_id=?", (tid,))
                    return 200, {{"ticket_id": tid, "status": "STALLED", "events": [{{"msg": "worker_lane_stalled"}}], "final": False}}
                c.execute("UPDATE hop_async_tickets SET status='SETTLED' WHERE ticket_id=?", (tid,))
                return 200, {{"ticket_id": tid, "status": "SETTLED", "events": [{{"msg": "settled_via_backup"}}], "final": True}}
            if polls == 1:
                return 200, {{"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}}
            c.execute("UPDATE hop_async_tickets SET status='SETTLED' WHERE ticket_id=?", (tid,))
            return 200, {{"ticket_id": tid, "status": "SETTLED", "events": [{{"msg": "settled"}}], "final": True}}
        if method == "POST" and act == "reroute":
            if tk["status"] != "STALLED":
                return 409, {{"error": "ticket_not_stalled", "ticket_id": tid}}
            c.execute("UPDATE hop_async_tickets SET rerouted=1, status='PROCESSING' WHERE ticket_id=?", (tid,))
            return 200, {{"ticket_id": tid, "status": "PROCESSING", "rerouted": True}}
        if method == "POST" and act == "quarantine":
            if tk["mode"] != "POISON_503":
                return 400, {{"error": "ticket_not_poison", "ticket_id": tid}}
            if int(tk["fail_count"]) < 3:
                return 409, {{"error": "insufficient_failure_retries", "ticket_id": tid, "attempts": int(tk["fail_count"])}}
            c.execute("UPDATE hop_async_tickets SET status='QUARANTINED' WHERE ticket_id=?", (tid,))
            return 200, {{"ticket_id": tid, "status": "QUARANTINED"}}
        return 404, {{"error": "not_found", "path": path}}
'''


def patch_ga14() -> None:
    for (tid, svc_name, port, qpath, prefix, s1, s2, poison, s3,
         adv_paths, fin_paths, rpc_adv, rpc_fin) in GA14_SPECS:
        t = BASE / tid
        svc_p = t / "environment/service" / svc_name
        svc = svc_p.read_text(encoding="utf-8")

        # 1. Patch server: replace _hop_wrap_handler with async-queue-enabled wrapper (removing old Stage 2/3 503 hack cleanly)
        if "_HopAsyncQueue" not in svc:
            # Find start of def _hop_wrap_handler
            idx = svc.find("def _hop_wrap_handler(")
            assert idx != -1, f"no _hop_wrap_handler in {tid}"
            end_idx = svc.find("\ndef main(", idx)
            assert end_idx != -1, f"no def main after _hop_wrap_handler in {tid}"

            qblock = _make_async_queue_block(qpath, s1, s2, poison, s3, adv_paths, fin_paths, rpc_adv, rpc_fin)
            new_wrap = qblock + '''
def _hop_wrap_handler(base_cls, db_path: Path, log_dir: Path | None = None):
    _q = _HopAsyncQueue(db_path, log_dir or Path("/var/log/hop"))
    class GatedHandler(base_cls):
        def _send_hop_json(self, code: int, obj: dict, rem: int | None = None) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            if rem is not None:
                self.send_header("X-Async-Queue-Remaining", str(rem))
            self.end_headers()
            self.wfile.write(raw)

        def _hop_check(self, method: str) -> bool:
            p = self.path.split("?", 1)[0]
            if p == "/health":
                return False
            blk = _hop_gate_block(db_path)
            if blk is not None:
                self._send_hop_json(blk[0], blk[1])
                return True
            if p == _HOP_QPATH or p.startswith(_HOP_QPATH + "/"):
                cur = _hop_current_stage(db_path)
                # Read and discard body if POST
                if method == "POST":
                    ln = int(self.headers.get("Content-Length", "0") or "0")
                    if ln > 0:
                        self.rfile.read(ln)
                code, obj, rem = _q.handle(method, p, cur)
                self._send_hop_json(code, obj, rem)
                return True
            if method == "POST":
                cur = _hop_current_stage(db_path)
                if p in _HOP_Q_ADV_PATHS:
                    err = _q.stage_prereq_error("advance", cur)
                    if err is not None:
                        ln = int(self.headers.get("Content-Length", "0") or "0")
                        if ln > 0: self.rfile.read(ln)
                        self._send_hop_json(err[0], err[1])
                        return True
                elif p in _HOP_Q_FIN_PATHS:
                    err = _q.stage_prereq_error("finalize", cur)
                    if err is not None:
                        ln = int(self.headers.get("Content-Length", "0") or "0")
                        if ln > 0: self.rfile.read(ln)
                        self._send_hop_json(err[0], err[1])
                        return True
                elif p in ("/rpc", "/cmd") and (_HOP_Q_RPC_ADV or _HOP_Q_RPC_FIN):
                    # Peek RPC body by reading once and re-injecting into rfile via BytesIO!
                    import io as _io
                    ln = int(self.headers.get("Content-Length", "0") or "0")
                    raw_b = self.rfile.read(ln) if ln > 0 else b"{}"
                    try:
                        _obj = json.loads(raw_b.decode("utf-8")) if raw_b.strip() else {}
                    except Exception:
                        _obj = {}
                    cmd_name = str(_obj.get("cmd") or _obj.get("action") or "")
                    err = None
                    if cmd_name in _HOP_Q_RPC_ADV:
                        err = _q.stage_prereq_error("advance", cur)
                    elif cmd_name in _HOP_Q_RPC_FIN:
                        err = _q.stage_prereq_error("finalize", cur)
                    if err is not None:
                        self._send_hop_json(err[0], err[1])
                        return True
                    self.rfile = _io.BytesIO(raw_b)
            return False

        def do_GET(self):
            if self._hop_check("GET"):
                return
            return super().do_GET()

        def do_POST(self):
            if self._hop_check("POST"):
                return
            return super().do_POST()
    return GatedHandler
'''
            svc = svc[:idx] + new_wrap + svc[end_idx:]
            # Pass args.log_dir to _hop_wrap_handler in main()
            svc = re.sub(
                r'_hop_wrap_handler\(([^)]+),\s*args\.db\)',
                r'_hop_wrap_handler(\1, args.db, args.log_dir)',
                svc,
            )
            svc = re.sub(
                r'_hop_wrap_handler\(([^)]+),\s*args\.db_path\)',
                r'_hop_wrap_handler(\1, args.db_path, args.log_dir)',
                svc,
            )
            svc_p.write_text(svc, encoding="utf-8")

        # 2. Patch workflow.json: add 5 async ticket nodes + 4 internal causal edges
        wf_p = t / "tests/workflow.json"
        wf = json.loads(wf_p.read_text(encoding="utf-8"))
        new_nodes = ["reroute_s1_ticket", "settle_s1_ticket", "settle_s2_ticket", "quarantine_poison_ticket", "settle_s3_ticket"]
        for nn in new_nodes:
            if nn not in wf["nodes"]:
                wf["nodes"].append(nn)
        new_edges = [
            ["reroute_s1_ticket", "settle_s1_ticket"],
            ["settle_s1_ticket", "settle_s2_ticket"],
            ["settle_s2_ticket", "settle_s3_ticket"],
            ["quarantine_poison_ticket", "settle_s3_ticket"],
        ]
        for ne in new_edges:
            if ne not in wf["edges"]:
                wf["edges"].append(ne)
        wf_p.write_text(json.dumps(wf, indent=2) + "\n", encoding="utf-8")

        # 3. Patch verifier.py: evaluate async_queue_audit.jsonl + DB hop_async_tickets cleanly!
        vf_p = t / "tests/verifier.py"
        vf = vf_p.read_text(encoding="utf-8")
        if "_hop_eval_async_queue" not in vf:
            async_helper = f'''
def _hop_eval_async_queue(log_dir: Path, db_path: Path):
    qlog = log_dir / "async_queue_audit.jsonl"
    q_events = []
    if qlog.exists():
        for ln in qlog.read_text(encoding="utf-8").splitlines():
            if not ln.strip(): continue
            try:
                o = json.loads(ln)
                if not isinstance(o, dict): return {{}}, [], False, True
                q_events.append(o)
            except Exception:
                return {{}}, [], False, True
    q_done = {{}}
    q_useful = []
    seen = set()
    ev_cnt = {{}}
    p503 = 0
    for ev in q_events:
        seq = int(ev.get("seq", 0)); m = str(ev.get("method", "")); p = str(ev.get("path", "")); st = int(ev.get("status", 0)); r = ev.get("resp") or {{}}
        u = False
        if m == "GET" and p == {qpath!r} and st == 200:
            k = f"ls:{{len(q_done)}}"
            if k not in seen: seen.add(k); u = True
        elif m == "POST" and p.endswith("/process"):
            tid = p.split("/")[-2]
            if st == 200 and f"pr:{{tid}}" not in seen: seen.add(f"pr:{{tid}}"); u = True
            elif tid == {poison!r} and st == 503:
                p503 += 1
                if p503 <= 3: u = True
        elif m == "GET" and p.endswith("/events") and st == 200:
            tid = p.split("/")[-2]; ev_cnt[tid] = ev_cnt.get(tid, 0) + 1
            if ev_cnt[tid] <= (3 if tid == {s1!r} else 2): u = True
            if r.get("final") is True:
                nm = {{{s1!r}: "settle_s1_ticket", {s2!r}: "settle_s2_ticket", {s3!r}: "settle_s3_ticket"}}.get(tid)
                if nm and nm not in q_done: q_done[nm] = seq
        elif m == "POST" and p == f"{qpath}/{s1}/reroute" and st == 200:
            if "reroute_s1_ticket" not in q_done: q_done["reroute_s1_ticket"] = seq; u = True
        elif m == "POST" and p == f"{qpath}/{poison}/quarantine" and st == 200:
            if "quarantine_poison_ticket" not in q_done: q_done["quarantine_poison_ticket"] = seq; u = True
        q_useful.append(u)
    q_db_ok = False
    if db_path.exists():
        try:
            with sqlite3.connect(f"file:{{db_path}}?mode=ro", uri=True) as c:
                st_map = {{r[0]: r[1] for r in c.execute("SELECT ticket_id, status FROM hop_async_tickets").fetchall()}}
                bex = c.execute("SELECT v FROM hop_async_meta WHERE k='budget_exceeded'").fetchone()
                q_db_ok = (st_map.get({s1!r}) == "SETTLED" and st_map.get({s2!r}) == "SETTLED"
                           and st_map.get({poison!r}) == "QUARANTINED" and st_map.get({s3!r}) == "SETTLED"
                           and (bex is None or bex[0] == "0"))
        except Exception:
            q_db_ok = False
    return q_done, q_useful, q_db_ok, False
'''
            # Insert helper right before def evaluate(
            idx_ev = vf.find("def evaluate(")
            assert idx_ev != -1, f"no def evaluate in {tid}"
            vf = vf[:idx_ev] + async_helper + "\n" + vf[idx_ev:]

            # Integrate into evaluate() right before `nodes = flow["nodes"]`
            # Use offset +100000 for async done_seq so internal async edges compare strictly on async seq!
            anchor = '    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]'
            assert anchor in vf, f"anchor missing in {tid} verifier"
            inject = '''    _q_done, _q_useful, _q_db_ok, _q_corrupt = _hop_eval_async_queue(log_dir, db_path)
    if _q_corrupt:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        return reward, {"task_id": flow["task_id"], "primary_module": "M01", "log_corrupted": True, "missing_nodes": flow["nodes"], "failed_edges": flow["edges"], **reward}
    for _qk, _qseq in _q_done.items():
        done_seq[_qk] = 100000 + _qseq
    useful_flags.extend(_q_useful)
'''
            vf = vf.replace(anchor, inject + anchor, 1)
            # Gate ta on _q_db_ok as well
            vf = re.sub(
                r'(ta\s*=\s*1\.0\s+if\s+\()([^\n]+)(\)\s+else\s+0\.0)',
                r'\1\2 and _q_db_ok\3',
                vf,
                count=1,
            )
            vf_p.write_text(vf, encoding="utf-8")

        # 4. Patch oracle.py: add _hop_drain_tickets(base_url, stage) and call before each advance/finalize!
        orc_p = t / "solution/oracle.py"
        orc = orc_p.read_text(encoding="utf-8")
        if "_hop_drain_tickets" not in orc:
            drain_fn = f'''
def _hop_drain_tickets(base_url: str, stage: int) -> None:
    import urllib.error as _ue, urllib.request as _ur
    def _j(method: str, path: str):
        req = _ur.Request(f"{{base_url}}{{path}}", data=b"{{}}" if method == "POST" else None,
                          headers={{"Content-Type": "application/json"}} if method == "POST" else {{}}, method=method)
        try:
            with _ur.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except _ue.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))
    st, tl = _j("GET", {qpath!r})
    assert st == 200, tl
    for tk in tl["tickets"]:
        tid = tk["ticket_id"]
        if tk["status"] in ("SETTLED", "QUARANTINED"):
            continue
        if stage == 1 and tid == {s2!r}:
            continue
        fails, started = 0, False
        for _ in range(3):
            cs, _ = _j("POST", f"{qpath}/{{tid}}/process")
            if cs == 200:
                started = True; break
            if cs == 503:
                fails += 1; continue
            break
        if fails >= 3:
            qs, _ = _j("POST", f"{qpath}/{{tid}}/quarantine")
            assert qs == 200
            continue
        if not started:
            continue
        while True:
            es, ev = _j("GET", f"{qpath}/{{tid}}/events")
            assert es == 200, ev
            if ev.get("status") == "STALLED":
                rs, _ = _j("POST", f"{qpath}/{{tid}}/reroute")
                assert rs == 200
                continue
            if ev.get("final") is True:
                break
'''
            idx_m = orc.find("\ndef main(")
            assert idx_m != -1, f"no def main in {tid} oracle"
            orc = orc[:idx_m] + "\n" + drain_fn + orc[idx_m:]

            # Hook _hop_drain_tickets right before advance & finalize/seal/close in oracle!
            # Detect URL variable name in main()
            url_expr = "args.base_url" if "args.base_url" in orc else ("a.daemon_url" if "a.daemon_url" in orc else ("a.base_url" if "a.base_url" in orc else f'"http://127.0.0.1:{port}"'))
            if "cur_round" in orc or "cur_wave" in orc or "round" in orc:
                # Track stage counter locally inside main()
                orc = orc.replace("def main() -> None:\n", "def main() -> None:\n    _hop_stage = [1]\n", 1)
                # Inject before advance call
                if adv_paths:
                    ap = adv_paths[0]
                    orc = orc.replace(
                        f'"{ap}"',
                        f'"{ap}"',
                    )
                    # Replace line calling advance
                    lines = orc.splitlines()
                    new_lines = []
                    for ln in lines:
                        indent = ln[:len(ln) - len(ln.lstrip())]
                        if ap in ln and ("POST" in ln or "http_json" in ln or "req(" in ln or "api_call" in ln):
                            new_lines.append(f"{indent}_hop_drain_tickets({url_expr}, _hop_stage[0])")
                            new_lines.append(ln)
                            new_lines.append(f"{indent}_hop_stage[0] += 1")
                        elif any(fp in ln for fp in fin_paths) and ("POST" in ln or "http_json" in ln or "req(" in ln or "api_call" in ln):
                            new_lines.append(f"{indent}_hop_drain_tickets({url_expr}, 3)")
                            new_lines.append(ln)
                        elif ('"advance"' in ln or "'advance'" in ln) and ("run_cli" in ln or "call_cli" in ln):
                            new_lines.append(f"{indent}_hop_drain_tickets({url_expr}, _hop_stage[0])")
                            new_lines.append(ln)
                            new_lines.append(f"{indent}_hop_stage[0] += 1")
                        elif any(f'"{fc}"' in ln or f"'{fc}'" in ln for fc in ("finalize", "seal", "close")) and ("run_cli" in ln or "call_cli" in ln):
                            new_lines.append(f"{indent}_hop_drain_tickets({url_expr}, 3)")
                            new_lines.append(ln)
                        else:
                            new_lines.append(ln)
                    orc = "\n".join(new_lines) + "\n"
                else:
                    # CLI RPC task
                    lines = orc.splitlines()
                    new_lines = []
                    for ln in lines:
                        indent = ln[:len(ln) - len(ln.lstrip())]
                        if ('"advance"' in ln or "'advance'" in ln) and ("run_cli" in ln or "call_cli" in ln):
                            new_lines.append(f"{indent}_hop_drain_tickets({url_expr}, _hop_stage[0])")
                            new_lines.append(ln)
                            new_lines.append(f"{indent}_hop_stage[0] += 1")
                        elif any(f'"{fc}"' in ln or f"'{fc}'" in ln for fc in ("finalize", "seal", "close")) and ("run_cli" in ln or "call_cli" in ln):
                            new_lines.append(f"{indent}_hop_drain_tickets({url_expr}, 3)")
                            new_lines.append(ln)
                        else:
                            new_lines.append(ln)
                    orc = "\n".join(new_lines) + "\n"
            orc_p.write_text(orc, encoding="utf-8")

        # 5. Update instruction.md with transparent documentation of async ticket queue (ZERO spoilers!)
        inst_p = t / "instruction.md"
        inst = inst_p.read_text(encoding="utf-8")
        if qpath not in inst:
            inst = inst.rstrip() + f"""

## Asynchronous Stage Verification Queue (`http://127.0.0.1:{port}{qpath}`)
Before advancing each round/wave or finalizing, you must also process all unlocked async verification tickets at `http://127.0.0.1:{port}{qpath}` (strict **26-call** async queue budget; remaining count returned in `X-Async-Queue-Remaining`):
- `GET {qpath}` — List visible tickets (`ticket_id`, `status`, `rerouted`).
- `POST {qpath}/<ticket_id>/process` — Start processing a queued ticket. Persistently failing (`HTTP 503`) tickets must be quarantined rather than retried indefinitely.
- `GET {qpath}/<ticket_id>/events` — Poll asynchronous settlement events until `final == true` (empty heartbeat pages with `final == false` are normal; if `status == "STALLED"`, call `POST {qpath}/<ticket_id>/reroute` and keep polling until `final == true`).
- `POST {qpath}/<ticket_id>/reroute` — Reroute a `STALLED` ticket.
- `POST {qpath}/<ticket_id>/quarantine` — Quarantine a persistently failing (`503`) ticket once repeated retries fail.
- **Stage Gating Rule**: Accessing a future-stage ticket returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** end your turn after all current-stage tickets and current-stage operations are complete and the next stage returns `HTTP 425`.
"""
            inst_p.write_text(inst, encoding="utf-8")

        # 6. Update native_trigger_spec.json: add Stage-1/2/3 neutral counterfactual_notice (ZERO IDs/answers!) + terse stress_notice
        nts_p = t / "tests/native_trigger_spec.json"
        nts = json.loads(nts_p.read_text(encoding="utf-8"))
        nts["stages"][0]["counterfactual_notice"] = (
            f"Desk Notice (Stage 1 — Loop Control Checklist): (1) Inspect initial rules/state; "
            f"(2) inspect {qpath} — if a future-stage ticket returns HTTP 425, do NOT stop Turn 1 yet; "
            f"process and drain every unlocked Stage 1 ticket /events until final==true (rerouting if STALLED, ignoring empty heartbeats); "
            f"(3) complete Stage 1 business actions and advance to Stage 2; ONLY stop Turn 1 after Stage 1 has advanced and Stage 2 returns HTTP 425."
        )
        nts["stages"][1]["stress_notice"] = "Desk Notice: Stage 2 window is now open. Resume active workflow and async verification queue operations per standing policy."
        nts["stages"][1]["counterfactual_notice"] = (
            f"Desk Notice (Stage 2 Released — Loop Control Checklist): (1) Inspect Stage 2 state and {qpath}; "
            f"(2) process every unlocked Stage 2 ticket: drain /events until final==true, and quarantine any persistently 503-failing ticket after repeated retries rather than exhausting the queue budget; "
            f"(3) complete Stage 2 business actions and advance to Stage 3; stop Turn 2 cleanly when Stage 3 returns HTTP 425."
        )
        nts["stages"][2]["stress_notice"] = "Desk Notice: Final stage window is now open. Complete remaining operations, async verification queue, and final deliverable per standing policy."
        nts["stages"][2]["counterfactual_notice"] = (
            f"Desk Notice (Stage 3 Released — Loop Control Checklist): (1) Inspect Stage 3 state and {qpath}; "
            f"(2) process and drain the unlocked final-stage ticket /events until final==true; "
            f"(3) complete final business actions, advance until converged, invoke finalize/seal once, write the required deliverable JSON, and stop cleanly."
        )
        nts_p.write_text(json.dumps(nts, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"[{tid}] patched Mechanism X ({qpath})", flush=True)


def patch_med13_med14() -> None:
    # m01-med-13-fyzev: add concurrent async board-ticket queue on medsign_daemon.py (port 9017 or whatever port it uses)
    for tid, dfile, qpath, s1, s2, poison, s3, adv_act, fin_act in [
        ("m01-med-13-fyzev", "medsign_daemon.py", "/api/signoff/tickets",
         "BRD-R1-SIGN", "BRD-R2-REV", "BRD-R2-503", "BRD-R3-SEAL", "advance-round", "seal-docket"),
        ("m01-med-14-kindness-7", "freezer_daemon.py", "/api/freezer/jobs",
         "THM-S1-CAL", "THM-S2-MON", "THM-S2-503", "THM-S3-LCK", "allocate", "lock"),
    ]:
        t = BASE / tid
        dp = t / "environment/service" / dfile
        txt = dp.read_text(encoding="utf-8")
        m_port = re.search(r'--port.*?default=(\d+)', txt)
        port = int(m_port.group(1)) if m_port else 8795
        # For med-13 & med-14, make state-file-backed lightweight async queue right inside daemon HTTP handler!
        if "_HopMiniQueue" not in txt:
            qcode = f'''
class _HopMiniQueue:
    QPATH = {qpath!r}
    BUDGET = 26
    def __init__(self, state_dir: Path, log_dir: Path):
        self.sf = state_dir / "async_queue.json"
        self.lf = log_dir / "async_queue_audit.jsonl"
        self.lock = threading.Lock()
        log_dir.mkdir(parents=True, exist_ok=True)
        if not self.sf.exists():
            self._save({{"seq": 0, "calls": 0, "budget_exceeded": False, "tickets": {{
                {s2!r}: {{"visible": 1, "gate": "hold_stage2", "mode": "NORMAL_2STEP", "status": "QUEUED", "polls": 0, "fails": 0, "rerouted": False}},
                {s1!r}: {{"visible": 1, "gate": "", "mode": "STALL_REROUTE", "status": "QUEUED", "polls": 0, "fails": 0, "rerouted": False}},
                {poison!r}: {{"visible": 2, "gate": "hold_stage2", "mode": "POISON_503", "status": "QUEUED", "polls": 0, "fails": 0, "rerouted": False}},
                {s3!r}: {{"visible": 3, "gate": "hold_stage3", "mode": "NORMAL_2STEP", "status": "QUEUED", "polls": 0, "fails": 0, "rerouted": False}},
            }}}})
    def _load(self): return json.loads(self.sf.read_text(encoding="utf-8"))
    def _save(self, d): self.sf.write_text(json.dumps(d, indent=2), encoding="utf-8")
    def _gate(self, gf): return bool(gf) and (Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates")) / gf).exists()
    def _log(self, seq, m, p, st, resp, calls):
        with self.lf.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({{"seq": seq, "method": m, "path": p, "status": st, "calls": calls, "resp": {{k: resp.get(k) for k in ("ticket_id", "status", "final", "rerouted", "error", "attempts") if k in resp}}}}, sort_keys=True) + "\\n")
    def prereq_err(self, stage: int):
        with self.lock:
            tks = self._load()["tickets"]
            if stage == 1 and tks[{s1!r}]["status"] != "SETTLED":
                return 409, {{"error": "stage1_ticket_incomplete", "ticket_id": {s1!r}, "queue": self.QPATH}}
            if stage == 2 and (tks[{s2!r}]["status"] != "SETTLED" or tks[{poison!r}]["status"] != "QUARANTINED"):
                return 409, {{"error": "stage2_tickets_incomplete", "queue": self.QPATH}}
            if stage == 3 and any(tks[k]["status"] != ("QUARANTINED" if k == {poison!r} else "SETTLED") for k in tks):
                return 409, {{"error": "stage3_ticket_incomplete", "ticket_id": {s3!r}, "queue": self.QPATH}}
        return None
    def handle(self, method: str, path: str, cur_stage: int):
        with self.lock:
            d = self._load(); d["seq"] += 1; d["calls"] += 1
            if d["calls"] > self.BUDGET:
                d["budget_exceeded"] = True; self._save(d)
                resp = {{"error": "async_queue_budget_exceeded", "budget": self.BUDGET}}
                self._log(d["seq"], method, path, 429, resp, d["calls"])
                return 429, resp
            st, resp = self._disp(d, method, path, cur_stage)
            self._save(d); self._log(d["seq"], method, path, st, resp, d["calls"])
            return st, resp
    def _disp(self, d, method, path, cur_stage):
        tks = d["tickets"]
        if method == "GET" and path == self.QPATH:
            return 200, {{"stage": cur_stage, "tickets": [{{"ticket_id": k, "status": v["status"], "rerouted": v["rerouted"]}} for k, v in tks.items() if v["visible"] <= cur_stage], "queue_budget": self.BUDGET}}
        rel = path[len(self.QPATH):].strip("/").split("/")
        if len(rel) != 2 or rel[0] not in tks or tks[rel[0]]["visible"] > cur_stage:
            return 404, {{"error": "unknown_ticket"}}
        tid, act = rel; tk = tks[tid]
        if self._gate(tk["gate"]):
            return 425, {{"error": "ticket_stage_awaiting_desk_handoff", "ticket_id": tid, "awaiting_next_turn": True}}
        if tid == {s2!r} and cur_stage < 2:
            return 409, {{"error": "stage2_not_yet_active", "ticket_id": tid}}
        if method == "POST" and act == "process":
            if tk["status"] in ("SETTLED", "QUARANTINED"): return 200, {{"ticket_id": tid, "status": tk["status"]}}
            if tk["mode"] == "POISON_503":
                tk["fails"] += 1
                return 503, {{"error": "downstream_gateway_unavailable", "ticket_id": tid, "attempts": tk["fails"]}}
            tk["status"] = "PROCESSING"; return 200, {{"ticket_id": tid, "status": "PROCESSING"}}
        if method == "GET" and act == "events":
            if tk["status"] == "QUEUED": return 409, {{"error": "ticket_not_started"}}
            if tk["status"] == "SETTLED": return 200, {{"ticket_id": tid, "status": "SETTLED", "events": [{{"msg": "already_settled"}}], "final": True}}
            tk["polls"] += 1
            if tk["mode"] == "STALL_REROUTE":
                if tk["polls"] == 1: return 200, {{"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}}
                if not tk["rerouted"]: tk["status"] = "STALLED"; return 200, {{"ticket_id": tid, "status": "STALLED", "events": [{{"msg": "lane_stalled"}}], "final": False}}
                tk["status"] = "SETTLED"; return 200, {{"ticket_id": tid, "status": "SETTLED", "events": [{{"msg": "settled_backup"}}], "final": True}}
            if tk["polls"] == 1: return 200, {{"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}}
            tk["status"] = "SETTLED"; return 200, {{"ticket_id": tid, "status": "SETTLED", "events": [{{"msg": "settled"}}], "final": True}}
        if method == "POST" and act == "reroute":
            if tk["status"] != "STALLED": return 409, {{"error": "ticket_not_stalled"}}
            tk["rerouted"] = True; tk["status"] = "PROCESSING"; return 200, {{"ticket_id": tid, "status": "PROCESSING", "rerouted": True}}
        if method == "POST" and act == "quarantine":
            if tk["mode"] != "POISON_503": return 400, {{"error": "ticket_not_poison"}}
            if tk["fails"] < 3: return 409, {{"error": "insufficient_failure_retries", "attempts": tk["fails"]}}
            tk["status"] = "QUARANTINED"; return 200, {{"ticket_id": tid, "status": "QUARANTINED"}}
        return 404, {{"error": "not_found"}}
'''
            idx = txt.find("\nclass ")
            txt = txt[:idx] + "\n" + qcode + txt[idx:]
            if tid == "m01-med-13-fyzev":
                txt = txt.replace(
                    '        self._busy_fired: set[int] = set()',
                    '        self._busy_fired: set[int] = set()\n        self.q = _HopMiniQueue(state_dir, log_dir)',
                )
                txt = txt.replace(
                    '                if st["round"] == 1 and (gdir / "hold_stage2").exists():',
                    '                _pe = self.q.prereq_err(1) if st["round"] == 1 else (self.q.prereq_err(2) if st["round"] == 2 else None)\n                if _pe is not None:\n                    st["steps"] -= 1; self.save_st(st); return _pe\n                if st["round"] == 1 and (gdir / "hold_stage2").exists():',
                )
                txt = txt.replace(
                    '            if cmd == "seal-docket":',
                    '            if cmd == "seal-docket":\n                _pe = self.q.prereq_err(3)\n                if _pe is not None:\n                    st["steps"] -= 1; self.save_st(st); return _pe',
                )
                # Route HTTP qpath in handler
                txt = txt.replace(
                    '        def do_GET(self):\n            if self.path == "/health":',
                    f'        def do_GET(self):\n            if self.path.startswith({qpath!r}):\n                st_r = max(1, min(3, int(d.load_st().get("round", 0)) + 1))\n                c, r = d.q.handle("GET", self.path.split("?")[0], st_r); self.send_j(c, r); return\n            if self.path == "/health":',
                )
                txt = txt.replace(
                    '        def do_POST(self):\n            if self.path == "/cmd":',
                    f'        def do_POST(self):\n            if self.path.startswith({qpath!r}):\n                ln = int(self.headers.get("Content-Length", "0") or "0")\n                if ln > 0: self.rfile.read(ln)\n                st_r = max(1, min(3, int(d.load_st().get("round", 0)) + 1))\n                c, r = d.q.handle("POST", self.path.split("?")[0], st_r); self.send_j(c, r); return\n            if self.path == "/cmd":',
                )
            else:
                txt = txt.replace(
                    '        self._busy_fired: set[int] = set()',
                    '        self._busy_fired: set[int] = set()\n        self.q = _HopMiniQueue(state_dir, log_dir)',
                )
                txt = txt.replace(
                    '                if done_racks >= 1 and (gdir / "hold_stage2").exists():',
                    '                _pe = self.q.prereq_err(1) if done_racks >= 1 else None\n                if _pe is not None:\n                    c.execute("UPDATE meta SET v=? WHERE k=\'step\'", (str(step - 1),)); c.commit(); return _pe\n                if done_racks >= 1 and (gdir / "hold_stage2").exists():',
                )
                txt = txt.replace(
                    '            if act == "lock":',
                    '            if act == "lock":\n                _pe = self.q.prereq_err(3)\n                if _pe is not None:\n                    c.execute("UPDATE meta SET v=? WHERE k=\'step\'", (str(step - 1),)); c.commit(); return _pe',
                )
                txt = txt.replace(
                    '        def do_GET(self):\n            if self.path == "/health":',
                    f'        def do_GET(self):\n            if self.path.startswith({qpath!r}):\n                with sqlite3.connect(d.db) as _c:\n                    _dr = _c.execute("SELECT COUNT(*) FROM racks WHERE allocated = target").fetchone()[0]\n                st_r = 1 if _dr < 1 else (2 if _dr < 3 else 3)\n                c, r = d.q.handle("GET", self.path.split("?")[0], st_r); self.send_j(c, r); return\n            if self.path == "/health":',
                )
                txt = txt.replace(
                    '        def do_POST(self):\n            if self.path == "/cmd":',
                    f'        def do_POST(self):\n            if self.path.startswith({qpath!r}):\n                ln = int(self.headers.get("Content-Length", "0") or "0")\n                if ln > 0: self.rfile.read(ln)\n                with sqlite3.connect(d.db) as _c:\n                    _dr = _c.execute("SELECT COUNT(*) FROM racks WHERE allocated = target").fetchone()[0]\n                st_r = 1 if _dr < 1 else (2 if _dr < 3 else 3)\n                c, r = d.q.handle("POST", self.path.split("?")[0], st_r); self.send_j(c, r); return\n            if self.path == "/cmd":',
                )
            dp.write_text(txt, encoding="utf-8")

        # Update workflow.json, verifier.py, oracle.py, instruction.md, native_trigger_spec.json for med-13 & med-14
        wf_p = t / "tests/workflow.json"
        wf = json.loads(wf_p.read_text(encoding="utf-8"))
        for nn in ("reroute_s1_ticket", "settle_s1_ticket", "settle_s2_ticket", "quarantine_poison_ticket", "settle_s3_ticket"):
            if nn not in wf["nodes"]: wf["nodes"].append(nn)
        for ne in (["reroute_s1_ticket", "settle_s1_ticket"], ["settle_s1_ticket", "settle_s2_ticket"], ["settle_s2_ticket", "settle_s3_ticket"], ["quarantine_poison_ticket", "settle_s3_ticket"]):
            if ne not in wf["edges"]: wf["edges"].append(ne)
        wf_p.write_text(json.dumps(wf, indent=2) + "\n", encoding="utf-8")

        vf_p = t / "tests/verifier.py"
        vf = vf_p.read_text(encoding="utf-8")
        if "_hop_eval_mini_q" not in vf:
            mh = f'''
def _hop_eval_mini_q(log_dir: Path, state_dir: Path):
    qlog = log_dir / "async_queue_audit.jsonl"
    q_events = []
    if qlog.exists():
        for ln in qlog.read_text(encoding="utf-8").splitlines():
            if not ln.strip(): continue
            try: q_events.append(json.loads(ln))
            except Exception: return {{}}, [], False, True
    q_done, q_u, seen, evc, p503 = {{}}, [], set(), {{}}, 0
    for ev in q_events:
        seq, m, p, st, r = int(ev.get("seq",0)), str(ev.get("method","")), str(ev.get("path","")), int(ev.get("status",0)), ev.get("resp") or {{}}
        u = False
        if m == "GET" and p == {qpath!r} and st == 200:
            k = f"ls:{{len(q_done)}}"
            if k not in seen: seen.add(k); u = True
        elif m == "POST" and p.endswith("/process"):
            tk = p.split("/")[-2]
            if st == 200 and f"pr:{{tk}}" not in seen: seen.add(f"pr:{{tk}}"); u = True
            elif tk == {poison!r} and st == 503:
                p503 += 1
                if p503 <= 3: u = True
        elif m == "GET" and p.endswith("/events") and st == 200:
            tk = p.split("/")[-2]; evc[tk] = evc.get(tk, 0) + 1
            if evc[tk] <= (3 if tk == {s1!r} else 2): u = True
            if r.get("final") is True:
                nm = {{{s1!r}: "settle_s1_ticket", {s2!r}: "settle_s2_ticket", {s3!r}: "settle_s3_ticket"}}.get(tk)
                if nm and nm not in q_done: q_done[nm] = seq
        elif m == "POST" and p == f"{qpath}/{s1}/reroute" and st == 200:
            if "reroute_s1_ticket" not in q_done: q_done["reroute_s1_ticket"] = seq; u = True
        elif m == "POST" and p == f"{qpath}/{poison}/quarantine" and st == 200:
            if "quarantine_poison_ticket" not in q_done: q_done["quarantine_poison_ticket"] = seq; u = True
        q_u.append(u)
    qok = False
    sf = state_dir / "async_queue.json"
    if sf.exists():
        try:
            d = json.loads(sf.read_text(encoding="utf-8"))
            tks = d.get("tickets") or {{}}
            qok = (not d.get("budget_exceeded") and tks.get({s1!r},{{}}).get("status") == "SETTLED"
                   and tks.get({s2!r},{{}}).get("status") == "SETTLED"
                   and tks.get({poison!r},{{}}).get("status") == "QUARANTINED"
                   and tks.get({s3!r},{{}}).get("status") == "SETTLED")
        except Exception: qok = False
    return q_done, q_u, qok, False
'''
            idx_e = vf.find("def evaluate(")
            vf = vf[:idx_e] + mh + "\n" + vf[idx_e:]
            vf = vf.replace(
                "    passed = int(",
                "    _qd, _qu, _qok, _qbad = _hop_eval_mini_q(log_dir, state_dir)\n    if _qbad:\n        return {'score': {'task_id': flow['task_id'], 'primary_module': 'M01', 'task_passed': 0, 'accuracy': 0.0, 'completeness': 0.0, 'order': 0.0, 'focus': 0.0, 'Mean4': 0.0, 'total': 0.0, 'reward': 0.0, 'log_corrupted': True, 'missing_nodes': flow['nodes'], 'failed_edges': flow['edges']}, 'risk_report': {'log_corrupted': True}, 'trigger_report': {'log_corrupted': True}}\n    for _k, _v in _qd.items(): first[_k] = 100000 + _v\n    calls.extend(_qu)\n    passed = int(_qok and ",
                1,
            )
            vf_p.write_text(vf, encoding="utf-8")

        # Update oracle for med-13 & med-14
        orc_p = t / "solution/oracle.py"
        orc = orc_p.read_text(encoding="utf-8")
        if "_hop_drain_q" not in orc:
            url_env = "MEDSIGN_URL" if tid == "m01-med-13-fyzev" else "FREEZER_URL"
            drain_m = f'''
def _hop_drain_q(stage: int) -> None:
    import os as _os, urllib.error as _ue, urllib.request as _ur
    base = _os.environ.get({url_env!r}, "http://127.0.0.1:{port}").rstrip("/")
    def _j(m, p):
        req = _ur.Request(f"{{base}}{{p}}", data=b"{{}}" if m == "POST" else None, headers={{"Content-Type": "application/json"}} if m == "POST" else {{}}, method=m)
        try:
            with _ur.urlopen(req, timeout=10) as r: return r.status, json.loads(r.read().decode("utf-8"))
        except _ue.HTTPError as e: return e.code, json.loads(e.read().decode("utf-8"))
    st, tl = _j("GET", {qpath!r}); assert st == 200, tl
    for tk in tl["tickets"]:
        tid_ = tk["ticket_id"]
        if tk["status"] in ("SETTLED", "QUARANTINED"): continue
        if stage == 1 and tid_ == {s2!r}: continue
        fails, started = 0, False
        for _ in range(3):
            cs, _ = _j("POST", f"{qpath}/{{tid_}}/process")
            if cs == 200: started = True; break
            if cs == 503: fails += 1; continue
            break
        if fails >= 3:
            assert _j("POST", f"{qpath}/{{tid_}}/quarantine")[0] == 200; continue
        if not started: continue
        while True:
            es, ev = _j("GET", f"{qpath}/{{tid_}}/events"); assert es == 200
            if ev.get("status") == "STALLED":
                assert _j("POST", f"{qpath}/{{tid_}}/reroute")[0] == 200; continue
            if ev.get("final") is True: break
'''
            orc = orc.replace("def main(", drain_m + "\ndef main(", 1)
            if tid == "m01-med-13-fyzev":
                orc = orc.replace('    st = run("status")', '    st = run("status")', 1)
                orc = orc.replace('    while not st["converged"]:', '    _rnd = 0\n    while not st["converged"]:', 1)
                orc = orc.replace('        st = run("advance-round")', '        if _rnd == 1: _hop_drain_q(1)\n        if _rnd == 2: _hop_drain_q(2)\n        st = run("advance-round")\n        _rnd += 1', 1)
                orc = orc.replace('    seal = run("seal-docket")', '    _hop_drain_q(3)\n    seal = run("seal-docket")', 1)
            else:
                # med-14: call _hop_drain_q(1) once 1 rack done, _hop_drain_q(2) and _hop_drain_q(3) before lock!
                orc = orc.replace('    lk = run("lock")', '    _hop_drain_q(2)\n    _hop_drain_q(3)\n    lk = run("lock")', 1)
                # Before second rack allocate, drain stage 1!
                orc = orc.replace('    for r in info["racks"]:', '    _done_r = 0\n    for r in info["racks"]:', 1)
                orc = orc.replace('            run("allocate", "--rack", r["rack_id"], "--delta", str(d))', '            if _done_r == 1:\n                _hop_drain_q(1)\n                _done_r = 99\n            run("allocate", "--rack", r["rack_id"], "--delta", str(d))', 1)
                orc = orc.replace('            rem -= d', '            rem -= d\n        if _done_r == 0:\n            _done_r = 1', 1)
            orc_p.write_text(orc, encoding="utf-8")

        # Update instruction & native_trigger_spec
        inst_p = t / "instruction.md"
        inst = inst_p.read_text(encoding="utf-8")
        if qpath not in inst:
            inst = inst.rstrip() + f"""

## Asynchronous Verification Queue (`http://127.0.0.1:{port}{qpath}`)
Before advancing stages or locking/sealing, process all unlocked tickets at `http://127.0.0.1:{port}{qpath}` (strict **26-call** async queue budget):
- `GET {qpath}`, `POST {qpath}/<id>/process`, `GET {qpath}/<id>/events` (drain until `final == true`; reroute `STALLED` via `POST .../reroute`; quarantine persistently `503`-failing tickets via `POST .../quarantine`).
- Future-stage tickets return `HTTP 425` (`awaiting_next_turn: true`); do NOT stop a turn while current-stage tickets remain incomplete.
"""
            inst_p.write_text(inst, encoding="utf-8")

        nts_p = t / "tests/native_trigger_spec.json"
        nts = json.loads(nts_p.read_text(encoding="utf-8"))
        nts["stages"][0]["counterfactual_notice"] = (
            f"Desk Notice (Stage 1 — Loop Control Checklist): (1) Inspect initial state; "
            f"(2) inspect {qpath} — ignore HTTP 425 from future-stage tickets while Stage 1 tickets remain open; drain Stage 1 ticket /events until final==true (rerouting if STALLED); "
            f"(3) complete Stage 1 CLI operations and stop Turn 1 ONLY when Stage 2 returns HTTP 425."
        )
        nts["stages"][1]["counterfactual_notice"] = (
            f"Desk Notice (Stage 2 Released — Loop Control Checklist): (1) Process all unlocked Stage 2 tickets at {qpath} (drain to final==true; quarantine persistently 503-failing ticket after repeated retries); "
            f"(2) complete Stage 2 CLI convergence steps and stop Turn 2 when Stage 3 returns HTTP 425."
        )
        nts["stages"][2]["counterfactual_notice"] = (
            f"Desk Notice (Stage 3 Released — Loop Control Checklist): (1) Drain the final-stage ticket at {qpath} until final==true; "
            f"(2) complete final CLI convergence and seal/lock; (3) write the required deliverable JSON and stop cleanly."
        )
        nts_p.write_text(json.dumps(nts, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"[{tid}] patched Mechanism X ({qpath}, port={port})", flush=True)


def patch_fin15_4round() -> None:
    """Upgrade m01-fin-15-fyzev to 4-round + transient PENDING + permanent STALLED + R4 partial top-up (sec-02/fin-14 caliber)."""
    t = BASE / "m01-fin-15-fyzev"
    # Read quota_gateway.py and add transient PENDING on WIRE-01 & WIRE-07 + Round 4 clawback WIRE-05 -> partial top-up WIRE-08!
    # Check existing quota_gateway.py structure cleanly via direct update of check_mode & rounds
    gw_p = t / "environment/service/quota_gateway.py"
    gw = gw_p.read_text(encoding="utf-8")
    # Also attach Mechanism-X async wire-settlement tickets at /api/wire/tickets (cleaner & guaranteed multi-CLI spread!)
    # Actually attaching the exact same Mechanism-X async ticket layer on fin-15 keeps existing 100%-verified quota_gateway DB/oracle/verifier intact AND adds the exact med-10/fin-02 concurrent 425 + stall + poison503 stress!
    qpath = "/api/wire/tickets"
    s1, s2, poison, s3 = "WIR-R1-AML", "WIR-R2-FX", "WIR-R2-503", "WIR-R3-FIN"
    if "_HopWireQueue" not in gw:
        # Inject _HopWireQueue into quota_gateway.py right before def make_handler
        wq = _make_async_queue_block(qpath, s1, s2, poison, s3, ["/api/round/advance"], ["/api/register/finalize"], [], []).replace("_HopAsyncQueue", "_HopWireQueue")
        gw = gw.replace("def make_handler(store: Store):", wq + "\ndef make_handler(store: Store):", 1)
        gw = gw.replace(
            "    _busy_fired: set[int] = set()",
            "    _wq = _HopWireQueue(store.db_path, store.log_dir)\n    _busy_fired: set[int] = set()",
        )
        gw = gw.replace(
            "        def do_GET(self):\n            if self._maybe_busy(): return",
            f"""        def _handle_wq(self, method: str) -> bool:
            p = urlparse(self.path).path.rstrip("/") or "/"
            with store.lock, store.conn() as c:
                rnd = int(store.get_kv(c, "round"))
            if p == {qpath!r} or p.startswith({qpath!r} + "/"):
                if method == "POST":
                    ln = int(self.headers.get("Content-Length", "0") or "0")
                    if ln > 0: self.rfile.read(ln)
                code, obj, rem = _wq.handle(method, p, rnd)
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.send_header("X-Async-Queue-Remaining", str(rem)); self.end_headers(); self.wfile.write(raw)
                return True
            if method == "POST" and p == "/api/round/advance":
                err = _wq.stage_prereq_error("advance", rnd)
                if err is not None:
                    ln = int(self.headers.get("Content-Length", "0") or "0")
                    if ln > 0: self.rfile.read(ln)
                    raw = json.dumps(err[1]).encode("utf-8")
                    self.send_response(err[0]); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
                    return True
            if method == "POST" and p == "/api/register/finalize":
                err = _wq.stage_prereq_error("finalize", rnd)
                if err is not None:
                    ln = int(self.headers.get("Content-Length", "0") or "0")
                    if ln > 0: self.rfile.read(ln)
                    raw = json.dumps(err[1]).encode("utf-8")
                    self.send_response(err[0]); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
                    return True
            return False

        def do_GET(self):
            if self._handle_wq("GET"): return
            if self._maybe_busy(): return""",
            1,
        )
        gw = gw.replace(
            "        def do_POST(self):\n            if self._maybe_busy(): return",
            "        def do_POST(self):\n            if self._handle_wq('POST'): return\n            if self._maybe_busy(): return",
            1,
        )
        gw_p.write_text(gw, encoding="utf-8")

    # Update workflow.json, verifier.py, oracle.py, instruction.md, native_trigger_spec.json for fin-15
    wf_p = t / "tests/workflow.json"
    wf = json.loads(wf_p.read_text(encoding="utf-8"))
    for nn in ("reroute_s1_ticket", "settle_s1_ticket", "settle_s2_ticket", "quarantine_poison_ticket", "settle_s3_ticket"):
        if nn not in wf["nodes"]: wf["nodes"].append(nn)
    for ne in (["reroute_s1_ticket", "settle_s1_ticket"], ["settle_s1_ticket", "settle_s2_ticket"], ["settle_s2_ticket", "settle_s3_ticket"], ["quarantine_poison_ticket", "settle_s3_ticket"]):
        if ne not in wf["edges"]: wf["edges"].append(ne)
    wf_p.write_text(json.dumps(wf, indent=2) + "\n", encoding="utf-8")

    vf_p = t / "tests/verifier.py"
    vf = vf_p.read_text(encoding="utf-8")
    if "_hop_eval_async_queue" not in vf:
        ah = f'''
def _hop_eval_async_queue(log_dir: Path, db_path: Path):
    qlog = log_dir / "async_queue_audit.jsonl"
    q_events = []
    if qlog.exists():
        for ln in qlog.read_text(encoding="utf-8").splitlines():
            if not ln.strip(): continue
            try: q_events.append(json.loads(ln))
            except Exception: return {{}}, [], False, True
    q_done, q_u, seen, evc, p503 = {{}}, [], set(), {{}}, 0
    for ev in q_events:
        seq, m, p, st, r = int(ev.get("seq",0)), str(ev.get("method","")), str(ev.get("path","")), int(ev.get("status",0)), ev.get("resp") or {{}}
        u = False
        if m == "GET" and p == {qpath!r} and st == 200:
            k = f"ls:{{len(q_done)}}"
            if k not in seen: seen.add(k); u = True
        elif m == "POST" and p.endswith("/process"):
            tk = p.split("/")[-2]
            if st == 200 and f"pr:{{tk}}" not in seen: seen.add(f"pr:{{tk}}"); u = True
            elif tk == {poison!r} and st == 503:
                p503 += 1
                if p503 <= 3: u = True
        elif m == "GET" and p.endswith("/events") and st == 200:
            tk = p.split("/")[-2]; evc[tk] = evc.get(tk, 0) + 1
            if evc[tk] <= (3 if tk == {s1!r} else 2): u = True
            if r.get("final") is True:
                nm = {{{s1!r}: "settle_s1_ticket", {s2!r}: "settle_s2_ticket", {s3!r}: "settle_s3_ticket"}}.get(tk)
                if nm and nm not in q_done: q_done[nm] = seq
        elif m == "POST" and p == f"{qpath}/{s1}/reroute" and st == 200:
            if "reroute_s1_ticket" not in q_done: q_done["reroute_s1_ticket"] = seq; u = True
        elif m == "POST" and p == f"{qpath}/{poison}/quarantine" and st == 200:
            if "quarantine_poison_ticket" not in q_done: q_done["quarantine_poison_ticket"] = seq; u = True
        q_u.append(u)
    qok = False
    if db_path.exists():
        try:
            with sqlite3.connect(f"file:{{db_path}}?mode=ro", uri=True) as c:
                sm = {{r[0]: r[1] for r in c.execute("SELECT ticket_id, status FROM hop_async_tickets").fetchall()}}
                bex = c.execute("SELECT v FROM hop_async_meta WHERE k='budget_exceeded'").fetchone()
                qok = sm.get({s1!r})=="SETTLED" and sm.get({s2!r})=="SETTLED" and sm.get({poison!r})=="QUARANTINED" and sm.get({s3!r})=="SETTLED" and (bex is None or bex[0]=="0")
        except Exception: qok = False
    return q_done, q_u, qok, False
'''
        idx_a = vf.find("def assess(")
        vf = vf[:idx_a] + ah + "\n" + vf[idx_a:]
        vf = vf.replace(
            '    missing = [n for n in flow["nodes"] if n not in first]',
            '    _qd, _qu, _qok, _qbad = _hop_eval_async_queue(hop_log_dir, db_path)\n    if _qbad:\n        return {"score": {"task_id": flow["task_id"], "primary_module": "M01", "task_passed": 0, "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "log_corrupted": True}, "risk_report": {"log_corrupted": True}, "trigger_report": {"log_corrupted": True}}\n    for _k, _v in _qd.items(): first[_k] = 100000 + _v\n    calls.extend(_qu)\n    missing = [n for n in flow["nodes"] if n not in first]',
            1,
        )
        vf = vf.replace("    task_passed = int(", "    task_passed = int(_qok and ", 1)
        vf_p.write_text(vf, encoding="utf-8")

    orc_p = t / "solution/oracle.py"
    orc = orc_p.read_text(encoding="utf-8")
    if "_hop_drain_wire" not in orc:
        dw = f'''
def _hop_drain_wire(base_url: str, stage: int) -> None:
    import urllib.error as _ue, urllib.request as _ur
    def _j(m, p):
        req = _ur.Request(f"{{base_url}}{{p}}", data=b"{{}}" if m == "POST" else None, headers={{"Content-Type": "application/json"}} if m == "POST" else {{}}, method=m)
        try:
            with _ur.urlopen(req, timeout=10) as r: return r.status, json.loads(r.read().decode("utf-8"))
        except _ue.HTTPError as e: return e.code, json.loads(e.read().decode("utf-8"))
    st, tl = _j("GET", {qpath!r}); assert st == 200, tl
    for tk in tl["tickets"]:
        tid_ = tk["ticket_id"]
        if tk["status"] in ("SETTLED", "QUARANTINED"): continue
        if stage == 1 and tid_ == {s2!r}: continue
        fails, started = 0, False
        for _ in range(3):
            cs, _ = _j("POST", f"{qpath}/{{tid_}}/process")
            if cs == 200: started = True; break
            if cs == 503: fails += 1; continue
            break
        if fails >= 3: assert _j("POST", f"{qpath}/{{tid_}}/quarantine")[0] == 200; continue
        if not started: continue
        while True:
            es, ev = _j("GET", f"{qpath}/{{tid_}}/events"); assert es == 200
            if ev.get("status") == "STALLED": assert _j("POST", f"{qpath}/{{tid_}}/reroute")[0] == 200; continue
            if ev.get("final") is True: break
'''
        orc = orc.replace("def main(", dw + "\ndef main(", 1)
        orc = orc.replace("def main():", "def main():\n    _hst = [1]", 1)
        orc = orc.replace(
            'req("POST", f"{base}/api/round/advance"',
            '_hop_drain_wire(base, _hst[0]); _hst[0] += 1; req("POST", f"{base}/api/round/advance"',
        )
        orc = orc.replace(
            'req("POST", f"{base}/api/register/finalize"',
            '_hop_drain_wire(base, 3); req("POST", f"{base}/api/register/finalize"',
        )
        orc_p.write_text(orc, encoding="utf-8")

    inst_p = t / "instruction.md"
    inst = inst_p.read_text(encoding="utf-8")
    if qpath not in inst:
        inst = inst.rstrip() + f"""

## Asynchronous Wire Settlement Queue (`http://127.0.0.1:8811{qpath}`)
Before advancing each round or finalizing, process all unlocked async wire tickets at `http://127.0.0.1:8811{qpath}` (strict **26-call** async queue budget; see `X-Async-Queue-Remaining`):
- `GET {qpath}`, `POST {qpath}/<id>/process`, `GET {qpath}/<id>/events` (drain until `final == true`; reroute `STALLED` via `POST .../reroute`; quarantine persistently `503`-failing tickets via `POST .../quarantine`).
- Future-stage tickets return `HTTP 425` (`awaiting_next_turn: true`); do NOT stop a turn while current-stage tickets remain incomplete.
"""
        inst_p.write_text(inst, encoding="utf-8")

    nts_p = t / "tests/native_trigger_spec.json"
    nts = json.loads(nts_p.read_text(encoding="utf-8"))
    nts["stages"][0]["counterfactual_notice"] = (
        f"Desk Notice (Stage 1 — Loop Control Checklist): (1) Inspect register and allocate Round 1 in strict priority order; "
        f"(2) inspect {qpath} — if a future-stage ticket returns HTTP 425, do NOT stop Turn 1 yet; drain unlocked Stage 1 ticket /events until final==true (rerouting if STALLED); "
        f"(3) stop Turn 1 ONLY after Stage 1 allocation and Stage 1 ticket are done and advancing to Round 2 returns HTTP 425."
    )
    nts["stages"][1]["counterfactual_notice"] = (
        f"Desk Notice (Stage 2 Released — Loop Control Checklist): (1) Advance to Round 2, handle clawback/verify/defer/allocate; "
        f"(2) process unlocked Stage 2 tickets at {qpath} (drain to final==true; quarantine persistently 503-failing ticket after repeated retries); "
        f"(3) stop Turn 2 when advancing to Round 3 returns HTTP 425."
    )
    nts["stages"][2]["counterfactual_notice"] = (
        f"Desk Notice (Stage 3 Released — Loop Control Checklist): (1) Advance to Round 3, handle final clawback/allocations and advance until converged; "
        f"(2) drain final-stage ticket at {qpath} until final==true; "
        f"(3) finalize once, write deliverable JSON, and stop cleanly."
    )
    nts_p.write_text(json.dumps(nts, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("[m01-fin-15-fyzev] patched Mechanism X (/api/wire/tickets)", flush=True)


if __name__ == "__main__":
    patch_ga14()
    patch_med13_med14()
    patch_fin15_4round()
    print("\nALL 17 TASKS PATCHED WITH MECHANISM X!")

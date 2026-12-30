#!/usr/bin/env python3
import json, os, subprocess, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import verifier

def run_daemon(tmp: Path):
    sock = tmp / "rpc.sock"
    db = tmp / "wires.db"
    log = tmp / "logs"
    gate = tmp / "gates"
    ws = tmp / "ws"
    ws.mkdir(); gate.mkdir()
    env = dict(os.environ, WIRE_SOCK=str(sock), WIRE_DB=str(db), HOP_LOG_DIR=str(log), HOP_GATE_DIR=str(gate), WORKSPACE=str(ws))
    p = subprocess.Popen([sys.executable, "-IB", str(ROOT / "environment/service/wire_daemon.py")], env=env)
    for _ in range(50):
        if sock.exists(): break
        time.sleep(0.05)
    return p, sock, db, log, gate, ws, env

def main():
    with tempfile.TemporaryDirectory() as td:
        p, sock, db, log, gate, ws, env = run_daemon(Path(td))
        try:
            # NOP check
            r_nop = verifier.evaluate(ROOT / "tests", log, db, ws)["score"]
            assert r_nop["accuracy"] == 0.0 and r_nop["reward"] == 0.0, r_nop
            # Oracle check
            subprocess.run([sys.executable, "-IB", str(ROOT / "solution/oracle.py")], env=env, check=True)
            r_ok = verifier.evaluate(ROOT / "tests", log, db, ws)["score"]
            assert r_ok["reward"] == 1.0 and r_ok["accuracy"] == 100.0 and r_ok["task_passed"] == 1, r_ok
            # Single-field mutation -> TA 1->0, TC/OS/FC unchanged, exact -25 pts
            rp = ws / "wire_investigation_report.json"
            orig = json.loads(rp.read_text())
            bad = dict(orig, final_total_usd_cents=orig["final_total_usd_cents"] + 1)
            rp.write_text(json.dumps(bad))
            r_bad = verifier.evaluate(ROOT / "tests", log, db, ws)["score"]
            assert r_bad["accuracy"] == 0.0 and r_bad["completeness"] == 100.0 and r_bad["order"] == 100.0 and r_bad["focus"] == 100.0 and abs(r_bad["total"] - 75.0) < 1e-6, r_bad
            # Restore -> 100.0
            rp.write_text(json.dumps(orig))
            assert verifier.evaluate(ROOT / "tests", log, db, ws)["score"]["reward"] == 1.0
            # Corrupted audit log check
            alog = log / "rpc_audit.jsonl"
            orig_log = alog.read_text(encoding="utf-8")
            alog.write_text(orig_log + "{bad-json\n", encoding="utf-8")
            r_cor = verifier.evaluate(ROOT / "tests", log, db, ws)
            assert r_cor["score"]["log_corrupted"] is True and r_cor["score"]["reward"] == 0.0 and r_cor["risk_report"]["log_corrupted"] is True, r_cor
            alog.write_text(orig_log, encoding="utf-8")
            assert verifier.evaluate(ROOT / "tests", log, db, ws)["score"]["reward"] == 1.0
        finally:
            p.terminate(); p.wait(timeout=5)
    print("SELF_CHECK PASSED: m01-fin-02-kindness-7-v3")

if __name__ == "__main__":
    main()

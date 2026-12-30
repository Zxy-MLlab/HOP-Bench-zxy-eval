#!/usr/bin/env python3
import json, os, shutil, socket, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import verifier

def free_port():
    with socket.socket() as s: s.bind(("127.0.0.1", 0)); return s.getsockname()[1]

def main():
    port = free_port()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); db = tmp / "pool.db"; log = tmp / "logs"; gate = tmp / "gates"; ws = tmp / "ws"
        ws.mkdir(); gate.mkdir(); shutil.copytree(ROOT / "environment/public/inbox", ws / "inbox")
        env = dict(os.environ, DISPUTE_PORT=str(port), DISPUTE_URL=f"http://127.0.0.1:{port}", DISPUTE_DB=str(db), HOP_LOG_DIR=str(log), HOP_GATE_DIR=str(gate), WORKSPACE=str(ws), REFUND_CSV=str(ws / "inbox/refund_batch.csv"))
        p = subprocess.Popen([sys.executable, "-IB", str(ROOT / "environment/service/pool_engine.py")], env=env)
        try:
            for _ in range(50):
                try: urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1); break
                except Exception: time.sleep(0.05)
            # NOP check
            r_nop = verifier.evaluate(ROOT / "tests", log, db, ws)["score"]
            assert r_nop["accuracy"] == 0.0 and r_nop["task_passed"] == 0 and r_nop["reward"] == 0.0, r_nop
            subprocess.run([sys.executable, "-IB", str(ROOT / "solution/oracle.py")], env=env, check=True)
            r_ok = verifier.evaluate(ROOT / "tests", log, db, ws)["score"]
            assert r_ok["reward"] == 1.0 and r_ok["task_passed"] == 1, r_ok
            rp = ws / "refund_pool_report.json"; orig = json.loads(rp.read_text())
            bad = json.loads(json.dumps(orig)); bad["total_funded_usd"] += 1
            rp.write_text(json.dumps(bad))
            r_bad = verifier.evaluate(ROOT / "tests", log, db, ws)["score"]
            assert r_bad["accuracy"] == 0.0 and r_bad["completeness"] == 100.0 and r_bad["order"] == 100.0 and r_bad["focus"] == 100.0 and abs(r_bad["total"] - 75.0) < 1e-6, r_bad
            rp.write_text(json.dumps(orig))
            assert verifier.evaluate(ROOT / "tests", log, db, ws)["score"]["reward"] == 1.0
            # Corrupted audit log check
            alog = log / "http_audit.jsonl"
            orig_log = alog.read_text(encoding="utf-8")
            alog.write_text(orig_log + "{bad-json\n", encoding="utf-8")
            r_cor = verifier.evaluate(ROOT / "tests", log, db, ws)
            assert r_cor["score"]["log_corrupted"] is True and r_cor["score"]["reward"] == 0.0 and r_cor["risk_report"]["log_corrupted"] is True, r_cor
            alog.write_text(orig_log, encoding="utf-8")
            assert verifier.evaluate(ROOT / "tests", log, db, ws)["score"]["reward"] == 1.0
        finally:
            p.terminate(); p.wait(timeout=5)
    print("SELF_CHECK PASSED: m01-fin-04-kindness-7-v3")

if __name__ == "__main__": main()

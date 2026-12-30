#!/usr/bin/env python3
import json, os, socket, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import verifier

def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]

def main():
    port = free_port()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        wal_dir, log_dir, gate_dir, ws = tmp / "wal", tmp / "logs", tmp / "gates", tmp / "ws"
        ws.mkdir(); gate_dir.mkdir()
        env = dict(os.environ, REFUND_PORT=str(port), REFUND_URL=f"http://127.0.0.1:{port}", REFUND_WAL_DIR=str(wal_dir), HOP_LOG_DIR=str(log_dir), HOP_GATE_DIR=str(gate_dir), WORKSPACE=str(ws))
        p = subprocess.Popen([sys.executable, "-IB", str(ROOT / "environment/service/wal_ledger.py")], env=env)
        try:
            for _ in range(50):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1); break
                except Exception:
                    time.sleep(0.05)
            r_nop = verifier.evaluate(ROOT / "tests", log_dir, wal_dir / "events.ndjson", ws)["score"]
            assert r_nop["accuracy"] == 0.0 and r_nop["reward"] == 0.0, r_nop
            subprocess.run([sys.executable, "-IB", str(ROOT / "solution/oracle.py")], env=env, check=True)
            r_ok = verifier.evaluate(ROOT / "tests", log_dir, wal_dir / "events.ndjson", ws)["score"]
            assert r_ok["reward"] == 1.0 and r_ok["task_passed"] == 1, r_ok
            rp = ws / "crossbank_refund_report.json"
            orig = json.loads(rp.read_text())
            rp.write_text(json.dumps(dict(orig, total_settled_cents=orig["total_settled_cents"] - 1)))
            r_bad = verifier.evaluate(ROOT / "tests", log_dir, wal_dir / "events.ndjson", ws)["score"]
            assert r_bad["accuracy"] == 0.0 and abs(r_bad["total"] - 75.0) < 1e-6, r_bad
            rp.write_text(json.dumps(orig))
            assert verifier.evaluate(ROOT / "tests", log_dir, wal_dir / "events.ndjson", ws)["score"]["reward"] == 1.0
            # Corrupted audit log check
            alog = log_dir / "http_audit.jsonl"
            orig_log = alog.read_text(encoding="utf-8")
            alog.write_text(orig_log + "{bad-json\n", encoding="utf-8")
            r_cor = verifier.evaluate(ROOT / "tests", log_dir, wal_dir / "events.ndjson", ws)
            assert r_cor["score"]["log_corrupted"] is True and r_cor["score"]["reward"] == 0.0 and r_cor["risk_report"]["log_corrupted"] is True, r_cor
            alog.write_text(orig_log, encoding="utf-8")
            assert verifier.evaluate(ROOT / "tests", log_dir, wal_dir / "events.ndjson", ws)["score"]["reward"] == 1.0
        finally:
            p.terminate(); p.wait(timeout=5)
    print("SELF_CHECK PASSED: m01-fin-02-renpeng-v3")

if __name__ == "__main__":
    main()

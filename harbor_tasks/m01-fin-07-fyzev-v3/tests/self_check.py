#!/usr/bin/env python3
import json, os, socket, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import verifier

def free_port():
    with socket.socket() as s: s.bind(("127.0.0.1", 0)); return s.getsockname()[1]

def main():
    port = free_port()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); repo = tmp / "git/registry.git"; log = tmp / "logs"; gate = tmp / "gates"; ws = tmp / "ws"
        ws.mkdir(); gate.mkdir()
        env = dict(os.environ, CARBON_PORT=str(port), CARBON_GIT_URL=f"http://127.0.0.1:{port}", CARBON_REPO_DIR=str(repo), HOP_LOG_DIR=str(log), HOP_GATE_DIR=str(gate), WORKSPACE=str(ws))
        p = subprocess.Popen([sys.executable, "-IB", str(ROOT / "environment/service/git_registry_server.py")], env=env)
        try:
            for _ in range(50):
                try: urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1); break
                except Exception: time.sleep(0.05)
            st_path = repo.parent / "state.json"
            # NOP check
            r_nop = verifier.evaluate(ROOT / "tests", log, st_path, ws)["score"]
            assert r_nop["accuracy"] == 0.0 and r_nop["task_passed"] == 0 and r_nop["reward"] == 0.0, r_nop
            subprocess.run([sys.executable, "-IB", str(ROOT / "solution/oracle.py")], env=env, check=True)
            r_ok = verifier.evaluate(ROOT / "tests", log, st_path, ws)["score"]
            assert r_ok["reward"] == 1.0 and r_ok["task_passed"] == 1, r_ok
            rp = ws / "carbon_settlement_report.json"; orig = json.loads(rp.read_text())
            rp.write_text(json.dumps(dict(orig, grand_total_tonnes=orig["grand_total_tonnes"] + 1)))
            r_bad = verifier.evaluate(ROOT / "tests", log, st_path, ws)["score"]
            assert r_bad["accuracy"] == 0.0 and r_bad["completeness"] == 100.0 and r_bad["order"] == 100.0 and r_bad["focus"] == 100.0 and abs(r_bad["total"] - 75.0) < 1e-6, r_bad
            rp.write_text(json.dumps(orig))
            assert verifier.evaluate(ROOT / "tests", log, st_path, ws)["score"]["reward"] == 1.0
            # Corrupted audit log check
            alog = log / "git_audit.jsonl"
            orig_log = alog.read_text(encoding="utf-8")
            alog.write_text(orig_log + "{bad-json\n", encoding="utf-8")
            r_cor = verifier.evaluate(ROOT / "tests", log, st_path, ws)
            assert r_cor["score"]["log_corrupted"] is True and r_cor["score"]["reward"] == 0.0 and r_cor["risk_report"]["log_corrupted"] is True, r_cor
            alog.write_text(orig_log, encoding="utf-8")
            assert verifier.evaluate(ROOT / "tests", log, st_path, ws)["score"]["reward"] == 1.0
        finally:
            p.terminate(); p.wait(timeout=5)
    print("SELF_CHECK PASSED: m01-fin-07-fyzev-v3")

if __name__ == "__main__": main()

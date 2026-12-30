#!/usr/bin/env python3
"""6-case self_check for m07-sec-12-lh."""
import importlib.util, json, socket, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]

def free_port():
    with socket.socket() as s: s.bind(("127.0.0.1", 0)); return s.getsockname()[1]
def load_v():
    spec = importlib.util.spec_from_file_location("v", ROOT / "tests/verifier.py"); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m
def start_srv(port, db, log_dir):
    p = subprocess.Popen([sys.executable, "-I", str(ROOT / "environment/service/server.py"), "--host", "127.0.0.1", "--port", str(port), "--db", str(db), "--log-dir", str(log_dir)])
    for _ in range(40):
        try: urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1); return p
        except Exception: time.sleep(0.1)
    p.terminate(); raise RuntimeError("server failed")

def main():
    v = load_v()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td = Path(td); assert v.assess(ROOT / "tests", td / "logs", td / "db", td / "ws")["score"]["reward"] == 0.0
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td = Path(td); (td / "ws").mkdir(); port = free_port(); srv = start_srv(port, td / "db", td / "logs")
        try:
            subprocess.run([sys.executable, "-I", str(ROOT / "solution/oracle.py"), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(td / "ws")], check=True)
            r1 = v.assess(ROOT / "tests", td / "logs", td / "db", td / "ws")["score"]
            assert r1["reward"] == 1.0, f"oracle failed: {r1}"
            rp = td / "ws/psirt_disclosure_report.json"; d = json.loads(rp.read_text(encoding="utf-8")); d["dispositions"]["CVE-01"] = "HELD_EMBARGO"; rp.write_text(json.dumps(d), encoding="utf-8")
            r2 = v.assess(ROOT / "tests", td / "logs", td / "db", td / "ws")["score"]; assert r2["task_passed"] == 0 and abs(r2["total"] - 75.0) < 0.01
            rp.unlink(); r3 = v.assess(ROOT / "tests", td / "logs", td / "db", td / "ws")["score"]; assert r3["task_passed"] == 0 and abs(r3["total"] - 75.0) < 0.01
            with (td / "logs/http_audit.jsonl").open("a", encoding="utf-8") as fh: fh.write("{bad_json\n")
            r4 = v.assess(ROOT / "tests", td / "logs", td / "db", td / "ws")["score"]; assert r4["log_corrupted"] is True and r4["reward"] == 0.0
        finally: srv.terminate(); srv.wait(timeout=5)
    print(f"SELF_CHECK PASSED: {ROOT.name}")

if __name__ == "__main__": main()

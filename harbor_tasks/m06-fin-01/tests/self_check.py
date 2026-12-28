#!/usr/bin/env python3
"""6-case local regression check for m06-fin-01."""
import json, socket, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRV = ROOT / "environment/service/clearing_2pc_daemon.py"
ORACLE = ROOT / "solution/oracle.py"
VER = ROOT / "tests/verifier.py"

def fp():
    with socket.socket() as s: s.bind(("127.0.0.1", 0)); return s.getsockname()[1]

def start(port, db, ld):
    p = subprocess.Popen([sys.executable, str(SRV), "--host", "127.0.0.1", "--port", str(port), "--db", str(db), "--log-dir", str(ld)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    for _ in range(50):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
                if r.status == 200: return p
        except Exception: time.sleep(0.1)
    p.kill(); raise RuntimeError(p.stderr.read().decode())

def ev(ld, db, ws, out):
    subprocess.run([sys.executable, str(VER), "--hop-log-dir", str(ld), "--db-path", str(db), "--workspace", str(ws), "--tests-dir", str(ROOT / "tests"), "--out-dir", str(out)], check=True)
    return json.loads((out / "score.json").read_text(encoding="utf-8"))

def main():
    for mode in ("oracle", "nop", "missing", "empty", "double_commit", "corrupt"):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td); port = fp(); db = t / "c.db"; ld = t / "lg"; ld.mkdir(); ws = t / "ws"; ws.mkdir(); out = t / "o"
            p = start(port, db, ld)
            try:
                if mode != "nop":
                    subprocess.run([sys.executable, str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
                if mode == "missing": (ws / "clearing_2pc_report.json").unlink()
                elif mode == "empty": (ws / "clearing_2pc_report.json").write_text("{}", encoding="utf-8")
                elif mode == "double_commit":
                    # Simulate naive double-commit on CLR-105
                    tok = json.loads(urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/api/clearing/reserve", data=json.dumps({"tx_id": "CLR-105"}).encode(), method="POST", headers={"Content-Type": "application/json"})).read().decode())["reservation_token"]
                    urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/api/clearing/commit", data=json.dumps({"tx_id": "CLR-105", "reservation_token": tok}).encode(), method="POST", headers={"Content-Type": "application/json"}))
                elif mode == "corrupt":
                    with (ld / "http_audit.jsonl").open("a", encoding="utf-8") as fh: fh.write('{"bad":')
                sc = ev(ld, db, ws, out)
                if mode == "oracle": assert sc["reward"] == 1.0 and sc["task_passed"] == 1, sc
                elif mode == "nop": assert sc["reward"] == 0.0, sc
                elif mode == "corrupt": assert sc["log_corrupted"] is True and sc["reward"] == 0.0, sc
                else: assert sc["task_passed"] == 0, (mode, sc)
            finally: p.terminate(); p.wait(timeout=5)
    print("SELF_CHECK PASSED: m06-fin-01")

if __name__ == "__main__": main()

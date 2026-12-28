#!/usr/bin/env python3
"""6-case local regression check for m08-fin-01."""
import json, socket, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRV = ROOT / "environment/service/nostro_svc.py"
ORACLE = ROOT / "solution/oracle.py"
VER = ROOT / "tests/verifier.py"

def fp():
    with socket.socket() as s: s.bind(("127.0.0.1", 0)); return s.getsockname()[1]

def start(port, db, ld, ws):
    p = subprocess.Popen([sys.executable, str(SRV), "--host", "127.0.0.1", "--port", str(port), "--db", str(db), "--log-dir", str(ld), "--workspace", str(ws)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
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
    for mode in ("oracle", "nop", "missing", "empty", "wrong", "corrupt"):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td); port = fp(); db = t / "n.db"; ld = t / "lg"; ld.mkdir(); ws = t / "ws"; (ws / "work").mkdir(parents=True); out = t / "o"
            (ws / "work/ephemeral.txt").write_text("should_be_wiped", encoding="utf-8")
            p = start(port, db, ld, ws)
            try:
                if mode != "nop":
                    subprocess.run([sys.executable, str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
                    assert not (ws / "work/ephemeral.txt").exists(), "workspace/work was not wiped on handoff!"
                if mode == "missing": (ws / "nostro_eod_reconciliation.json").unlink()
                elif mode == "empty": (ws / "nostro_eod_reconciliation.json").write_text("{}", encoding="utf-8")
                elif mode == "wrong":
                    d = json.loads((ws / "nostro_eod_reconciliation.json").read_text(encoding="utf-8"))
                    d["global_net_usd"] = 0
                    (ws / "nostro_eod_reconciliation.json").write_text(json.dumps(d), encoding="utf-8")
                elif mode == "corrupt":
                    with (ld / "http_audit.jsonl").open("a", encoding="utf-8") as fh: fh.write('{"bad":')
                sc = ev(ld, db, ws, out)
                if mode == "oracle": assert sc["reward"] == 1.0 and sc["task_passed"] == 1, sc
                elif mode == "nop": assert sc["reward"] == 0.0, sc
                elif mode == "corrupt": assert sc["log_corrupted"] is True and sc["reward"] == 0.0, sc
                else: assert sc["task_passed"] == 0, (mode, sc)
            finally: p.terminate(); p.wait(timeout=5)
    print("SELF_CHECK PASSED: m08-fin-01")

if __name__ == "__main__": main()

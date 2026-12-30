#!/usr/bin/env python3
import json, os, socket, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DAEMON = ROOT / "environment/service/soc_timeline_daemon.py"
CLI = ROOT / "environment/service/soc_timeline_cli.py"
ORACLE = ROOT / "solution/oracle.py"
VER = ROOT / "tests/verifier.py"

def fp():
    with socket.socket() as s: s.bind(("127.0.0.1", 0)); return s.getsockname()[1]

def start(port, sd, ld, ws):
    p = subprocess.Popen([sys.executable, str(DAEMON), "--host", "127.0.0.1", "--port", str(port), "--state-dir", str(sd), "--log-dir", str(ld), "--workspace", str(ws)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    for _ in range(50):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
                if r.status == 200: return p
        except Exception: time.sleep(0.1)
    p.kill(); raise RuntimeError(p.stderr.read().decode())

def ev(ld, sd, ws, out):
    subprocess.run([sys.executable, str(VER), "--hop-log-dir", str(ld), "--state-dir", str(sd), "--workspace", str(ws), "--tests-dir", str(ROOT / "tests"), "--out-dir", str(out)], check=True)
    return json.loads((out / "score.json").read_text(encoding="utf-8"))

def main():
    for mode in ("oracle", "nop", "missing", "empty", "wrong", "corrupt"):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td); port = fp(); sd = t / "st"; sd.mkdir(); ld = t / "lg"; ld.mkdir(); ws = t / "ws"; (ws / "work").mkdir(parents=True); out = t / "o"
            (ws / "work/tmp.txt").write_text("wipe", encoding="utf-8")
            env = os.environ.copy(); env["SOCTL_URL"] = f"http://127.0.0.1:{port}"
            p = start(port, sd, ld, ws)
            try:
                if mode != "nop":
                    subprocess.run([sys.executable, str(ORACLE), "--cli", str(CLI), "--workspace", str(ws)], env=env, check=True)
                    assert not (ws / "work/tmp.txt").exists()
                if mode == "missing": (ws / "soc_ir_timeline_final.json").unlink()
                elif mode == "empty": (ws / "soc_ir_timeline_final.json").write_text("{}", encoding="utf-8")
                elif mode == "wrong":
                    d = json.loads((ws / "soc_ir_timeline_final.json").read_text(encoding="utf-8")); d["aggregate_risk"] = 0
                    (ws / "soc_ir_timeline_final.json").write_text(json.dumps(d), encoding="utf-8")
                elif mode == "corrupt":
                    with (ld / "cli_audit.jsonl").open("a", encoding="utf-8") as fh: fh.write('{"bad":')
                sc = ev(ld, sd, ws, out)
                if mode == "oracle": assert sc["reward"] == 1.0 and sc["task_passed"] == 1, sc
                elif mode == "nop": assert sc["reward"] == 0.0, sc
                elif mode == "corrupt": assert sc["log_corrupted"] is True and sc["reward"] == 0.0, sc
                else: assert sc["task_passed"] == 0, (mode, sc)
            finally: p.terminate(); p.wait(timeout=5)
    print("SELF_CHECK PASSED: m08-sec-02")

if __name__ == "__main__": main()

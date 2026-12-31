#!/usr/bin/env python3
"""6-case local regression check for m01-med-13-fyzev (root-isolated daemon)."""
from __future__ import annotations
import json, os, shutil, socket, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DAEMON = ROOT / "environment/service/medsign_daemon.py"
CLI = ROOT / "environment/service/medsign_cli.py"
INIT = ROOT / "environment/service/init_signoff_repo.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_daemon(port: int, sd: Path, ld: Path, ws: Path):
    p = subprocess.Popen(
        [sys.executable, str(DAEMON), "--host", "127.0.0.1", "--port", str(port),
         "--state-dir", str(sd), "--log-dir", str(ld), "--workspace", str(ws)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    for _ in range(50):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
                if r.status == 200:
                    return p
        except Exception:
            time.sleep(0.1)
    p.kill()
    raise RuntimeError(f"Daemon failed: {p.stderr.read().decode()}")


def eval_run(ld: Path, sd: Path, ws: Path, out: Path) -> dict:
    subprocess.run(
        [sys.executable, str(VERIFIER), "--hop-log-dir", str(ld), "--state-dir", str(sd),
         "--workspace", str(ws), "--tests-dir", str(TESTS_DIR), "--out-dir", str(out)],
        check=True,
    )
    return json.loads((out / "score.json").read_text(encoding="utf-8"))


def main():
    for mode in ("oracle", "nop", "missing", "empty", "wrong", "corrupt"):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td); port = free_port()
            sd = tmp / "state"; sd.mkdir(); ld = tmp / "log"; ld.mkdir(); ws = tmp / "ws"; ws.mkdir(); out = tmp / "out"
            subprocess.run([sys.executable, str(INIT), "--state-dir", str(sd), "--workspace", str(ws)], check=True)
            env = os.environ.copy(); env["MEDSIGN_URL"] = f"http://127.0.0.1:{port}"
            p = start_daemon(port, sd, ld, ws)
            try:
                if mode != "nop":
                    subprocess.run([sys.executable, str(ORACLE), "--cli", str(CLI), "--state-dir", str(sd), "--workspace", str(ws)], env=env, check=True)
                if mode == "missing": (ws / "clinical_signoff_closure.json").unlink()
                elif mode == "empty": (ws / "clinical_signoff_closure.json").write_text("{}", encoding="utf-8")
                elif mode == "wrong":
                    d = json.loads((ws / "clinical_signoff_closure.json").read_text(encoding="utf-8"))
                    d["rounds_taken"] = 99
                    (ws / "clinical_signoff_closure.json").write_text(json.dumps(d), encoding="utf-8")
                elif mode == "corrupt":
                    with (ld / "cli_audit.jsonl").open("a", encoding="utf-8") as fh:
                        fh.write('{"corrupt":')
                s = eval_run(ld, sd, ws, out)
                if mode == "oracle": assert s["reward"] == 1.0 and s["task_passed"] == 1, s
                elif mode == "nop": assert s["reward"] == 0.0 and s["task_passed"] == 0, s
                elif mode == "corrupt": assert s["log_corrupted"] is True and s["reward"] == 0.0, s
                else: assert s["task_passed"] == 0 and s["accuracy"] == 0.0, (mode, s)
            finally:
                p.terminate(); p.wait(timeout=5)
    print("SELF_CHECK PASSED: m01-med-13-fyzev")


if __name__ == "__main__":
    main()

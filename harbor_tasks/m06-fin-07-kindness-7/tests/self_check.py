#!/usr/bin/env python3
"""Self-check (empty, oracle, one_field_wrong) for m06-fin-07-kindness-7."""

import importlib.util, json, os, shutil, socket, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def load_verifier():
    spec = importlib.util.spec_from_file_location("v", ROOT / "tests" / "verifier.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def start_srv(port, db, log_dir, env_extra=None):
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    p = subprocess.Popen([sys.executable, "-I", str(ROOT / "environment" / "service" / "custody_api.py"),
                          "--host", "127.0.0.1", "--port", str(port), "--db", str(db), "--log-dir", str(log_dir)],
                         env=env)
    for _ in range(40):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
            return p
        except Exception:
            time.sleep(0.1)
    p.terminate()
    raise RuntimeError("server failed")


def main():
    v = load_verifier()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td = Path(td)
        r0 = v.assess(ROOT / "tests", td / "logs", td / "db.sqlite", td / "ws")["score"]
        assert r0["reward"] == 0.0 and r0["task_passed"] == 0, r0
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td = Path(td); ws = td / "ws"; (ws / "public").mkdir(parents=True)
        shutil.copy2(ROOT / "environment" / "public" / "manifest.json", ws / "public" / "manifest.json")
        port = free_port()
        srv = start_srv(port, td / "db.sqlite", td / "logs")
        try:
            subprocess.run([sys.executable, "-I", str(ROOT / "solution" / "oracle.py"),
                            "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            r1 = v.assess(ROOT / "tests", td / "logs", td / "db.sqlite", ws)["score"]
            assert r1["reward"] == 1.0 and r1["task_passed"] == 1, r1
            rp = ws / "clearing_correction_report.json"
            d = json.loads(rp.read_text(encoding="utf-8"))
            d["total_net"] += 1
            rp.write_text(json.dumps(d), encoding="utf-8")
            r2 = v.assess(ROOT / "tests", td / "logs", td / "db.sqlite", ws)["score"]
            assert r2["task_passed"] == 0 and abs(r2["total"] - 75.0) < 0.01, r2
            # missing_report -> task_passed=0, total=75.0
            rp.unlink()
            r3 = v.assess(ROOT / "tests", td / "logs", td / "db.sqlite", ws if "ws" in locals() else td / "ws")["score"]
            assert r3["task_passed"] == 0 and abs(r3["total"] - 75.0) < 0.01, r3
            # corrupt_log -> log_corrupted=True, reward=0.0
            with (td / "logs" / "http_audit.jsonl").open("a", encoding="utf-8") as fh:
                fh.write("{corrupt_half_json\n")
            r4 = v.assess(ROOT / "tests", td / "logs", td / "db.sqlite", ws if "ws" in locals() else td / "ws")["score"]
            assert r4["log_corrupted"] is True and r4["reward"] == 0.0, r4
        finally:
            srv.terminate(); srv.wait(timeout=5)
    # Baseline oracle -> 1.0
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        td = Path(td); ws = td / "ws"; (ws / "public").mkdir(parents=True)
        shutil.copy2(ROOT / "environment" / "public" / "manifest.json", ws / "public" / "manifest.json")
        port = free_port()
        srv = start_srv(port, td / "db.sqlite", td / "logs", env_extra={"HOP_EVAL_GROUP": "baseline"})
        old_grp = os.environ.get("HOP_EVAL_GROUP")
        os.environ["HOP_EVAL_GROUP"] = "baseline"
        try:
            subprocess.run([sys.executable, "-I", str(ROOT / "solution" / "oracle.py"),
                            "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            rb = v.assess(ROOT / "tests", td / "logs", td / "db.sqlite", ws)["score"]
            assert rb["reward"] == 1.0 and rb["task_passed"] == 1, rb
        finally:
            if old_grp is None:
                os.environ.pop("HOP_EVAL_GROUP", None)
            else:
                os.environ["HOP_EVAL_GROUP"] = old_grp
            srv.terminate(); srv.wait(timeout=5)
    print(f"SELF_CHECK PASSED: {ROOT.name}")


if __name__ == "__main__":
    main()

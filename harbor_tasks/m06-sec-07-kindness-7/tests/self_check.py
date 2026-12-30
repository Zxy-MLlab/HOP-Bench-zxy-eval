#!/usr/bin/env python3
from __future__ import annotations
import json, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

TDIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TDIR / "tests"))
import verifier

def run_case(name: str, port: int, fn):
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); ws = tmp / "ws"; ws.mkdir()
        env = os.environ.copy()
        env.update({"ARCHIVE_HOST": "127.0.0.1", "ARCHIVE_PORT": str(port), "ARCHIVE_SCENARIO": str(TDIR / "environment/service/scenario.json"), "ARCHIVE_DB_PATH": str(tmp / "vault.db"), "HOP_LOG_DIR": str(tmp / "logs")})
        proc = subprocess.Popen([sys.executable, "-I", str(TDIR / "environment/service/server.py")], env=env)
        try:
            for _ in range(40):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1); break
                except Exception:
                    time.sleep(0.1)
            fn(port, ws, tmp)
            res = verifier.assess(TDIR / "tests", tmp / "logs", tmp / "vault.db", ws)
            sc = res["score"]
            print(f"[m06-sec-07:{name}] total={sc['total']:.2f} (acc={sc['accuracy']:.2f}, comp={sc['completeness']:.2f}, ord={sc['order']:.2f}, foc={sc['focus']:.2f})")
            return res
        finally:
            proc.terminate(); proc.wait(timeout=5)

def main():
    def run_o(port, ws, _tmp, rev=False):
        env = os.environ.copy(); env["ARCHIVE_URL"] = f"http://127.0.0.1:{port}"; env["WORKSPACE"] = str(ws)
        code = f"import importlib.util; s=importlib.util.spec_from_file_location('o', r'{TDIR / 'solution/oracle.py'}'); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); m.run_oracle(reverse_order={rev})"
        subprocess.run([sys.executable, "-c", code], env=env, check=True)
    assert run_case("oracle", 18811, lambda p,w,t: run_o(p,w,t,False))["score"]["total"] == 100.0
    assert run_case("alt_rev", 18812, lambda p,w,t: run_o(p,w,t,True))["score"]["total"] == 100.0
    assert run_case("nop", 18813, lambda p,w,t: None)["score"]["total"] == 0.0
    def miss(p,w,t): run_o(p,w,t,False); (w / "archive_recovery_report.json").unlink()
    assert run_case("missing_report", 18814, miss)["score"]["accuracy"] == 0.0
    def corrupt(p,w,t): run_o(p,w,t,False); open(t / "logs/http_audit.jsonl", "a").write("{bad\n")
    r5 = run_case("corrupt_log", 18815, corrupt)
    assert r5["score"]["total"] == 0.0 and r5["score"]["log_corrupted"] is True
    # Skill counterfactual: tamper 1 field in final report -> Pass 1->0, Total drops from 100 to 75!
    def one_wrong(p, w, t):
        run_o(p,w,t,False)
        rp = w / 'archive_recovery_report.json'
        obj = json.loads(rp.read_text(encoding='utf-8'))
        obj['grand_total_mib'] = -999999 if isinstance(obj.get('grand_total_mib'), (int, float)) else []
        rp.write_text(json.dumps(obj), encoding='utf-8')
    rw_res = run_case('one_field_wrong', 19102, one_wrong)
    assert rw_res['score']['task_passed'] == 0 and rw_res['score']['accuracy'] == 0.0 and rw_res['score']['total'] == 75.0, rw_res['score']

    print("m06-sec-07 ALL PASSED")

if __name__ == "__main__":
    main()

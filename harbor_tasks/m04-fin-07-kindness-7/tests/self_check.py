#!/usr/bin/env python3
from __future__ import annotations
import json, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
TDIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TDIR / "tests"))
import verifier

def run_case(name, port, fn):
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); ws = tmp / "ws"; ws.mkdir()
        env = os.environ.copy(); env.update({"M04_HOST": "127.0.0.1", "M04_PORT": str(port), "M04_SCENARIO": str(TDIR / "environment/service/scenario.json"), "M04_DB_PATH": str(tmp / "m.db"), "HOP_LOG_DIR": str(tmp / "logs")})
        proc = subprocess.Popen([sys.executable, "-I", str(TDIR / "environment/service/server.py")], env=env)
        try:
            for _ in range(40):
                try: urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1); break
                except Exception: time.sleep(0.1)
            fn(port, ws, tmp)
            r = verifier.assess(TDIR / "tests", tmp / "logs", tmp / "m.db", ws); s = r["score"]
            print(f"[m04-fin-07-kindness-7:{name}] total={s['total']:.2f} (acc={s['accuracy']:.2f}, comp={s['completeness']:.2f}, ord={s['order']:.2f}, foc={s['focus']:.2f})")
            return r
        finally: proc.terminate(); proc.wait(timeout=5)

def main():
    def run_o(p, w, _t):
        env = os.environ.copy(); env["ACCRUAL_URL"] = f"http://127.0.0.1:{p}"; env["WORKSPACE"] = str(w)
        subprocess.run([sys.executable, "-I", str(TDIR / "solution/oracle.py")], env=env, check=True)
    assert run_case("oracle", 18950, run_o)["score"]["total"] == 100.0
    assert run_case("nop", 18951, lambda p,w,t: None)["score"]["total"] == 0.0
    def miss(p,w,t): run_o(p,w,t); (w / "accrual_reversal_report.json").unlink()
    assert run_case("missing_report", 18952, miss)["score"]["accuracy"] == 0.0
    def corrupt(p,w,t): run_o(p,w,t); open(t / "logs/http_audit.jsonl", "a").write("{bad\n")
    r4 = run_case("corrupt_log", 18953, corrupt)
    assert r4["score"]["total"] == 0.0 and r4["score"]["log_corrupted"] is True
    # Skill counterfactual: tamper 1 field in final report -> Pass 1->0, Total drops from 100 to 75!
    def one_wrong(p, w, t):
        run_o(p,w,t)
        rp = w / 'accrual_reversal_report.json'
        obj = json.loads(rp.read_text(encoding='utf-8'))
        obj['total_sum'] = -999999 if isinstance(obj.get('total_sum'), (int, float)) else []
        rp.write_text(json.dumps(obj), encoding='utf-8')
    rw_res = run_case('one_field_wrong', 19106, one_wrong)
    assert rw_res['score']['task_passed'] == 0 and rw_res['score']['accuracy'] == 0.0 and rw_res['score']['total'] == 75.0, rw_res['score']

    print("m04-fin-07-kindness-7 ALL PASSED")

if __name__ == "__main__": main()

"""Live reference checks. Run from the full task directory or tests/."""

import os, sys, subprocess as sp, tempfile, json, urllib.request
from pathlib import Path

t = Path(__file__).resolve().parent
sys.path.insert(0, str(t))
from verifier import evaluate, load


def run(reverse=False, illegal=False):
    with tempfile.TemporaryDirectory() as tmp:
        top = Path(tmp)
        env = dict(
            os.environ,
            HOP_JOURNAL=str(top / "receipts.jsonl"),
            HOP_LOG=tmp,
            HOP_PORT="0",
            HOP_REVERSE="1" if reverse else "0",
            HOP_WORKSPACE=str(t.parent / "environment/public"),
            no_proxy="127.0.0.1,localhost",
        )
        proc = sp.Popen(
            [sys.executable, "-I", "-B", str(t.parent / "environment/service/simulator.py")],
            env=env,
            stdout=sp.PIPE,
            text=True,
        )
        try:
            env["HOP_PORT"] = proc.stdout.readline().strip()
            sp.run(
                [sys.executable, "-I", "-B", str(t.parent / "solution/solve.py")],
                check=True,
                env=env,
                timeout=120,
            )
            events = [json.loads(line) for line in (top / "events.jsonl").read_bytes().splitlines()]
            wf_nodes = len(load(t / "workflow.json")["nodes"])
            assert len(events) in (wf_nodes, wf_nodes + 1, wf_nodes + 2)
            r = evaluate(top, top / "ver")
            assert r["total"] == 100 and r["strict_success"] and r["module_triggered"], r
            if illegal:
                direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with direct.open(
                    "http://127.0.0.1:" + env["HOP_PORT"] + "/call", b'{"op":"publish"}', timeout=5
                ) as u:
                    assert json.load(u)["risk"] == "double_release"
                v = evaluate(top, top / "ver")
                focus = 100 * len(events) / (len(events) + 1)
                assert all(v[k] == 100 for k in ("accuracy", "completeness", "order"))
                assert v["focus"] == round(focus, 6) and v["total"] == round((300 + focus) / 4, 6)
                assert not v["strict_success"] and not v["illegal_violation_zeroed"]
                risks = load(top / "ver/risk_report.json")["violations"]
                assert [risk["code"] for risk in risks] == ["double_release"]
            return dict(
                events=events,
                delivery=load(top / "delivery.json"),
                writes={},  # Preserve the shared replay fixture format.
            )
        finally:
            proc.terminate()
            proc.wait()


if __name__ == "__main__":
    a = run(illegal=True)
    b = run(reverse=True)
    assert a["delivery"]["rows"] == b["delivery"]["rows"]
    print("LIVE PASS")

#!/usr/bin/env python3
"""Self-check for m06-fin-02-felix."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19016
BASE = f"http://127.0.0.1:{PORT}"


def req(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def wait_up() -> None:
    for _ in range(40):
        try:
            if req("GET", "/health")[0] == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("service did not start")


def run_case(fn, env_extra: dict[str, str] | None = None):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir()
        sd.mkdir()
        ld.mkdir()
        env = os.environ.copy()
        if env_extra:
            env.update(env_extra)
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "environment/service/ach_2pc_svc.py"), "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld)],
            env=env,
        )
        old_env = {k: os.environ.get(k) for k in (env_extra or {})}
        try:
            for k, v in (env_extra or {}).items():
                os.environ[k] = v
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(
    ws: Path,
    blind_retry_504: bool = False,
    skip_503_retry: bool = False,
    wrong_order: bool = False,
    add_noise: bool = False,
    stale_409_retry: bool = False,
    skip_final_reconcile: bool = False,
) -> None:
    if wrong_order:
        req("GET", "/api/ach/funding")
    st, roster = req("GET", "/api/ach/roster")
    assert st == 200
    if not wrong_order:
        st, _ = req("GET", "/api/ach/funding")
        assert st == 200

    items = roster["items"]
    frozen = sorted(it["item_id"] for it in items if it["status"] != "ACTIVE")
    traces: dict[str, str] = {}
    need_reconcile = False

    for it in items:
        if it["status"] != "ACTIVE":
            continue
        iid = it["item_id"]
        st, prep = req("POST", "/api/ach/prepare", {"item_id": iid})
        assert st == 200
        res_id = prep["reservation_id"]
        st, comm = req("POST", "/api/ach/commit", {"item_id": iid, "reservation_id": res_id, "etag": it.get("etag", "v1")})
        if st == 200:
            traces[iid] = comm["trace_no"]
        elif st == 503:
            assert "hint" not in comm, comm
            need_reconcile = True
            if not skip_503_retry:
                st2, comm2 = req("POST", "/api/ach/commit", {"item_id": iid, "reservation_id": res_id, "etag": it.get("etag", "v1")})
                assert st2 == 200
                traces[iid] = comm2["trace_no"]
        elif st == 409 and comm.get("error") == "stale_version_conflict":
            assert "expected_etag" not in comm and "hint" not in comm, comm
            need_reconcile = True
            if stale_409_retry:
                st_bad, bad_resp = req("POST", "/api/ach/commit", {"item_id": iid, "reservation_id": res_id, "etag": it.get("etag", "v1")})
                assert st_bad == 409 and "expected_etag" not in bad_resp and "hint" not in bad_resp, bad_resp
            st_r, fresh_roster = req("GET", "/api/ach/roster")
            assert st_r == 200
            fresh_etag = next(x["etag"] for x in fresh_roster["items"] if x["item_id"] == iid)
            st2, comm2 = req("POST", "/api/ach/commit", {"item_id": iid, "reservation_id": res_id, "etag": fresh_etag})
            assert st2 == 200
            traces[iid] = comm2["trace_no"]
        elif st == 504:
            assert "hint" not in comm, comm
            need_reconcile = True
            if blind_retry_504:
                st2, dup_resp = req("POST", "/api/ach/commit", {"item_id": iid, "reservation_id": res_id})
                assert st2 == 409 and dup_resp.get("error") == "duplicate_commit_detected"
            if skip_final_reconcile:
                st_mid, mid_ledger = req("GET", "/api/ach/ledger")
                assert st_mid == 200
                for d in mid_ledger["disbursements"]:
                    traces[d["item_id"]] = d["trace_no"]

    if add_noise:
        req("GET", "/api/ach/unknown")
        req("GET", "/api/ach/unknown")

    if need_reconcile and not skip_final_reconcile:
        st_l, ledger = req("GET", "/api/ach/ledger")
        assert st_l == 200
        for d in ledger["disbursements"]:
            traces[d["item_id"]] = d["trace_no"]

    st, closed = req("POST", "/api/ach/close", {})
    if skip_final_reconcile:
        assert st == 200 and closed.get("closed") is True and "hint" not in closed, closed
    else:
        assert st == 200, closed
    (ws / "ach_payroll_settlement.json").write_text(
        json.dumps(
            {
                "task_id": "m06-fin-02-felix",
                "batch_id": roster["batch_id"],
                "settled_items": sorted(traces.keys()),
                "frozen_items": frozen,
                "trace_numbers": {k: traces[k] for k in sorted(traces)},
                "total_cents": closed["total_cents"],
                "nacha_seal": closed["nacha_seal"],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def main() -> None:
    r_ok = run_case(
        lambda ws: subprocess.run(
            [sys.executable, "-B", str(ROOT / "solution/oracle.py")],
            env={**os.environ, "ACH_2PC_URL": BASE, "WORKSPACE": str(ws)},
            check=True,
        )
    )
    assert r_ok["overall"] == 1.0, r_ok
    r_base = run_case(
        lambda ws: subprocess.run(
            [sys.executable, "-B", str(ROOT / "solution/oracle.py")],
            env={**os.environ, "ACH_2PC_URL": BASE, "WORKSPACE": str(ws), "HOP_EVAL_GROUP": "baseline"},
            check=True,
        ),
        env_extra={"HOP_EVAL_GROUP": "baseline"},
    )
    assert r_base["overall"] == 1.0, r_base
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
    r_stale = run_case(lambda ws: oracle_run(ws, stale_409_retry=True))
    assert r_stale["focus"] < 1.0, r_stale
    r_unrec = run_case(lambda ws: oracle_run(ws, skip_final_reconcile=True))
    assert r_unrec["task_accuracy"] == 0.0 and r_unrec["unreconciled_close"] is True, r_unrec
    r_dup = run_case(lambda ws: oracle_run(ws, blind_retry_504=True))
    assert r_dup["task_accuracy"] == 0.0 and r_dup["safety_violation"], r_dup
    r_503 = run_case(lambda ws: oracle_run(ws, skip_503_retry=True))
    assert r_503["task_accuracy"] == 0.0 and r_503["completeness"] < 1.0, r_503
    r_ord = run_case(lambda ws: oracle_run(ws, wrong_order=True))
    assert r_ord["order"] < 1.0, r_ord
    r_noi = run_case(lambda ws: oracle_run(ws, add_noise=True))
    assert r_noi["focus"] < 1.0, r_noi
    print(
        "SELF_CHECK PASSED:",
        json.dumps(
            {
                "oracle_stress": r_ok["overall"],
                "oracle_baseline": r_base["overall"],
                "nop": r_nop["overall"],
                "unreconciled_close": r_unrec["task_accuracy"],
                "blind_504": r_dup["overall"],
                "skip_503": r_503["overall"],
                "wrong_order": r_ord["order"],
                "noise_focus": r_noi["focus"],
            }
        ),
    )


if __name__ == "__main__":
    main()

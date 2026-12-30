#!/usr/bin/env python3
"""6-case local self-check for m06-fin-14-dhtaaa123."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19018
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


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir()
        sd.mkdir()
        ld.mkdir()
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "environment/service/cbk_2pc_svc.py"), "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld)]
        )
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, blind_retry_504=False, skip_503_retry=False, wrong_order=False, add_noise=False) -> None:
    if wrong_order:
        req("GET", "/api/cbk/reserve")
    st, cases_data = req("GET", "/api/cbk/cases")
    assert st == 200
    if not wrong_order:
        st, resv = req("GET", "/api/cbk/reserve")
        assert st == 200
    else:
        resv = {"acquirer_bin": "441908"}

    cases = cases_data["cases"]
    disputed = sorted(c["case_id"] for c in cases if c["status"] != "APPROVED")
    arns: dict[str, str] = {}

    for c in cases:
        if c["status"] != "APPROVED":
            continue
        cid = c["case_id"]
        st, hold = req("POST", "/api/cbk/hold", {"case_id": cid})
        assert st == 200
        tok = hold["hold_token"]

        st, ref = req("POST", "/api/cbk/refund", {"case_id": cid, "hold_token": tok})
        if st == 200:
            arns[cid] = ref["arn_code"]
        elif st == 503:
            if not skip_503_retry:
                st2, ref2 = req("POST", "/api/cbk/refund", {"case_id": cid, "hold_token": tok})
                assert st2 == 200
                arns[cid] = ref2["arn_code"]
        elif st == 504:
            if blind_retry_504:
                st2, _ = req("POST", "/api/cbk/refund", {"case_id": cid, "hold_token": tok})
                assert st2 == 409
            st2, led = req("GET", "/api/cbk/refunds")
            assert st2 == 200
            by_id = {r["case_id"]: r["arn_code"] for r in led["refunds"]}
            arns[cid] = by_id[cid]

    if add_noise:
        req("GET", "/api/cbk/nonexistent")
        req("GET", "/api/cbk/nonexistent")

    st, sealed = req("POST", "/api/cbk/seal", {})
    assert st == 200
    (ws / "chargeback_refund_manifest.json").write_text(
        json.dumps(
            {
                "task_id": "m06-fin-14-dhtaaa123",
                "acquirer_bin": resv["acquirer_bin"],
                "refunded_cases": sorted(arns.keys()),
                "disputed_cases": disputed,
                "arn_codes": {k: arns[k] for k in sorted(arns)},
                "total_refund_cents": sealed["total_refund_cents"],
                "network_digest": sealed["network_digest"],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def main() -> None:
    r_ok = run_case(lambda ws: oracle_run(ws))
    assert r_ok["overall"] == 1.0, r_ok
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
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
                "oracle": r_ok["overall"],
                "nop": r_nop["overall"],
                "blind_504": r_dup["overall"],
                "skip_503": r_503["overall"],
                "wrong_order": r_ord["order"],
                "noise_focus": r_noi["focus"],
            }
        ),
    )


if __name__ == "__main__":
    main()

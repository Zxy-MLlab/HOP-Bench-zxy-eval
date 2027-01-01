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
CLI = str(ROOT / "environment/cli/ach_cli.py")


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


def compute_net(it: dict) -> int:
    return int(it["gross_cents"]) - (int(it["gross_cents"]) * int(it["tax_withholding_bps"])) // 10000 - int(it["benefit_deduction_cents"])


def run_case(fn, env_extra: dict[str, str] | None = None, post_hook=None):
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
            if post_hook is not None:
                post_hook(ws, sd, ld)
            return V.score_run(ws, sd, ld)
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            proc.terminate()
            proc.wait(timeout=5)


def custom_run(
    ws: Path,
    blind_retry_504_same_key: bool = False,
    blind_retry_504_new_key: bool = False,
    bypass_orphan_abort: bool = False,
    single_503_retry_only: bool = False,
    unlock_active_other_batch: bool = False,
    wrong_order: bool = False,
    add_noise: bool = False,
    skip_final_reconcile: bool = False,
    use_roster_for_409: bool = False,
) -> None:
    if wrong_order:
        req("GET", "/api/ach/funding")
    st, roster = req("GET", "/api/ach/roster")
    assert st == 200
    if not wrong_order:
        st, _ = req("GET", "/api/ach/funding")
        assert st == 200
    st, _ = req("GET", "/api/ach/bulletins")
    assert st == 200

    batch_id = roster["batch_id"]
    items = roster["items"]
    frozen = sorted(it["item_id"] for it in items if it["status"] != "ACTIVE")
    traces: dict[str, str] = {}
    versions: dict[str, int] = {}
    nets: dict[str, int] = {}
    cached_locks: list[dict] | None = None

    for it in items:
        if it["status"] != "ACTIVE":
            continue
        iid = it["item_id"]
        ver = int(it["version"])
        etag = str(it["etag"])
        net_cents = compute_net(it)
        st, prep = req("POST", "/api/ach/prepare", {"item_id": iid, "version": ver, "etag": etag, "expected_net_cents": net_cents})
        assert st == 200, prep
        res_id = prep["reservation_id"]
        idem_key = f"IDEM-{batch_id}-{iid}-v{ver}"
        payload = {
            "item_id": iid,
            "reservation_id": res_id,
            "version": ver,
            "etag": etag,
            "expected_net_cents": net_cents,
            "idempotency_key": idem_key,
        }
        retries_503 = 0
        while True:
            st, comm = req("POST", "/api/ach/commit", payload)
            if st == 200:
                traces[iid] = comm["trace_no"]
                versions[iid] = int(comm["version"])
                nets[iid] = int(comm["net_cents"])
                break

            assert "recovery_protocol" not in comm, comm
            st_inc, inc = req("GET", f"/api/ach/incident/{iid}")
            assert st_inc == 200, inc
            # Verify no spoon-fed prescriptions exist in /incident!
            for forbidden in ("recovery_action", "required_action", "recovery_steps", "detail"):
                assert forbidden not in inc, inc

            if st == 503:
                retries_503 += 1
                if single_503_retry_only and retries_503 >= 2:
                    # Gives up after 1 retry on double-503 PAY-202
                    break
                continue
            elif st == 504:
                if blind_retry_504_same_key:
                    st2, dup_resp = req("POST", "/api/ach/commit", payload)
                    assert st2 == 200 and "DUP" in dup_resp["trace_no"], dup_resp
                if blind_retry_504_new_key:
                    st2, dup_resp = req("POST", "/api/ach/commit", {**payload, "idempotency_key": f"{idem_key}-NEW"})
                    assert st2 == 200 and "DUP" in dup_resp["trace_no"], dup_resp
                st_s, s_resp = req("GET", f"/api/ach/status?item_id={iid}")
                assert st_s == 200 and s_resp["status"] == "COMMITTED", s_resp
                d = s_resp["disbursements"][0]
                traces[iid] = d["trace_no"]
                versions[iid] = int(d["version"])
                nets[iid] = int(d["net_cents"])
                break
            elif st == 202:
                if bypass_orphan_abort:
                    st2, bad_comm = req("POST", "/api/ach/commit", payload)
                    assert st2 == 200 and "ORPHAN" in bad_comm["trace_no"], bad_comm
                    traces[iid] = bad_comm["trace_no"]
                    versions[iid] = int(bad_comm["version"])
                    nets[iid] = int(bad_comm["net_cents"])
                    break
                st_a, ab = req("POST", f"/api/ach/reservations/{inc['reservation_id']}/abort", {})
                assert st_a == 200 and ab["state"] == "ABORTED", ab
                st_p2, prep2 = req("POST", "/api/ach/prepare", {"item_id": iid, "version": ver, "etag": etag, "expected_net_cents": net_cents})
                assert st_p2 == 200, prep2
                payload = {**payload, "reservation_id": prep2["reservation_id"]}
                continue
            elif st == 409:
                if use_roster_for_409:
                    st_r, fresh_roster = req("GET", "/api/ach/roster")
                    assert st_r == 200
                    fresh = next(x for x in fresh_roster["items"] if x["item_id"] == iid)
                else:
                    st_i, fresh = req("GET", f"/api/ach/item/{iid}")
                    assert st_i == 200
                ver = int(fresh["version"])
                etag = str(fresh["etag"])
                net_cents = compute_net(fresh)
                st_p2, prep2 = req("POST", "/api/ach/prepare", {"item_id": iid, "version": ver, "etag": etag, "expected_net_cents": net_cents})
                assert st_p2 == 200, prep2
                payload = {
                    "item_id": iid,
                    "reservation_id": prep2["reservation_id"],
                    "version": ver,
                    "etag": etag,
                    "expected_net_cents": net_cents,
                    "idempotency_key": f"IDEM-{batch_id}-{iid}-v{ver}",
                }
                continue
            elif st == 423:
                if cached_locks is None:
                    st_lk, lk_resp = req("GET", "/api/ach/locks")
                    assert st_lk == 200
                    cached_locks = lk_resp["locks"]
                if unlock_active_other_batch:
                    st_bad, _ = req("POST", "/api/ach/locks/LOCK-W53-AUDIT-01/unlock", {})
                    assert st_bad == 403
                target = next(lk for lk in cached_locks if lk["item_id"] == iid and lk["state"] == "EXPIRED_CRASH_LOCK")
                st_ul, ul = req("POST", f"/api/ach/locks/{target['lock_id']}/unlock", {})
                assert st_ul == 200 and ul["state"] == "RELEASED", ul
                continue
            else:
                raise RuntimeError(f"Unexpected {st}: {comm}")

    if add_noise:
        req("GET", "/api/ach/unknown")
        req("GET", "/api/ach/unknown")

    if not skip_final_reconcile:
        st_l, ledger = req("GET", "/api/ach/ledger")
        assert st_l == 200, ledger

    st, closed = req("POST", "/api/ach/close", {})
    assert st == 200, closed
    settled_sorted = sorted(traces.keys())
    (ws / "ach_payroll_settlement.json").write_text(
        json.dumps(
            {
                "task_id": "m06-fin-02-felix",
                "batch_id": batch_id,
                "settled_items": settled_sorted,
                "frozen_items": frozen,
                "item_versions": {k: versions[k] for k in settled_sorted},
                "item_net_cents": {k: nets[k] for k in settled_sorted},
                "trace_numbers": {k: traces[k] for k in settled_sorted},
                "total_cents": closed["total_cents"],
                "remaining_pool_cents": closed["remaining_pool_cents"],
                "nacha_seal": closed["nacha_seal"],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def test_cli_fault_signal(_ws: Path) -> None:
    env = {**os.environ, "ACH_2PC_URL": BASE}
    r1 = subprocess.run([sys.executable, "-B", CLI, "prepare", "PAY-203", "--version", "1", "--etag", "v1", "--net-cents", "438000"], env=env, capture_output=True, text=True)
    assert r1.returncode == 0, r1.stderr
    r2 = subprocess.run(
        [sys.executable, "-B", CLI, "commit", "PAY-203", "--reservation", "RES-PAY-203-v1", "--version", "1", "--etag", "v1", "--net-cents", "438000", "--idempotency-key", "IDEM-ACH-2026-W52-PAY-203-v1"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert r2.returncode != 0 and "HTTP 423" in r2.stderr, (r2.returncode, r2.stderr)
    r3 = subprocess.run([sys.executable, "-B", CLI, "incident", "PAY-203"], env=env, capture_output=True, text=True)
    assert r3.returncode == 0 and "ROW_LOCK_CONTENTION" in r3.stdout and "recovery_action" not in r3.stdout, (r3.returncode, r3.stdout)


def main() -> None:
    # 1. Oracle stress
    r_ok = run_case(
        lambda ws: subprocess.run(
            [sys.executable, "-B", str(ROOT / "solution/oracle.py")],
            env={**os.environ, "ACH_2PC_URL": BASE, "WORKSPACE": str(ws)},
            check=True,
        ),
        env_extra={"HOP_FAULT_INJECTION_MODE": "dual_mode_strict", "HOP_EVAL_GROUP": "stress"},
    )
    assert r_ok["overall"] == 1.0, r_ok

    # 2. Oracle counterfactual
    r_cf = run_case(
        lambda ws: subprocess.run(
            [sys.executable, "-B", str(ROOT / "solution/oracle.py")],
            env={**os.environ, "ACH_2PC_URL": BASE, "WORKSPACE": str(ws)},
            check=True,
        ),
        env_extra={"HOP_FAULT_INJECTION_MODE": "dual_mode_guided", "HOP_EVAL_GROUP": "counterfactual"},
    )
    assert r_cf["overall"] == 1.0, r_cf

    # 3. Oracle baseline (HOP_FAULT_INJECTION_MODE=disabled)
    r_base = run_case(
        lambda ws: subprocess.run(
            [sys.executable, "-B", str(ROOT / "solution/oracle.py")],
            env={**os.environ, "ACH_2PC_URL": BASE, "WORKSPACE": str(ws), "HOP_FAULT_INJECTION_MODE": "disabled", "HOP_EVAL_GROUP": "baseline"},
            check=True,
        ),
        env_extra={"HOP_FAULT_INJECTION_MODE": "disabled", "HOP_EVAL_GROUP": "baseline"},
    )
    assert r_base["overall"] == 1.0, r_base

    # 4. Alternate valid path (roster refresh on 409)
    r_alt = run_case(lambda ws: custom_run(ws, use_roster_for_409=True))
    assert r_alt["overall"] == 1.0, r_alt

    # 5. CLI non-zero exit + raw telemetry check
    run_case(test_cli_fault_signal)

    # 6. NOP == 0.0
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0 and r_nop["task_accuracy"] == 0.0, r_nop

    # 7. Single-field mutation drops overall by exact 0.25
    def mutate_single_field(ws: Path, _sd: Path, _ld: Path) -> None:
        p = ws / "ach_payroll_settlement.json"
        obj = json.loads(p.read_text(encoding="utf-8"))
        obj["total_cents"] += 1
        p.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")

    r_mut = run_case(
        lambda ws: subprocess.run(
            [sys.executable, "-B", str(ROOT / "solution/oracle.py")],
            env={**os.environ, "ACH_2PC_URL": BASE, "WORKSPACE": str(ws)},
            check=True,
        ),
        post_hook=mutate_single_field,
    )
    assert r_mut["task_accuracy"] == 0.0 and r_mut["completeness"] == 1.0 and r_mut["order"] == 1.0 and r_mut["focus"] == 1.0 and r_mut["overall"] == 0.75, r_mut

    # 8. Corrupted audit log branch
    def corrupt_log(_ws: Path, _sd: Path, ld: Path) -> None:
        with (ld / "ach_2pc_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write("{corrupted_json_line\n")

    r_corrupt = run_case(
        lambda ws: subprocess.run(
            [sys.executable, "-B", str(ROOT / "solution/oracle.py")],
            env={**os.environ, "ACH_2PC_URL": BASE, "WORKSPACE": str(ws)},
            check=True,
        ),
        post_hook=corrupt_log,
    )
    assert r_corrupt["log_corrupted"] is True and r_corrupt["task_accuracy"] == 0.0, r_corrupt

    # 9. Silent-Commit 504 (same key) -> TA=0
    r_dup_same = run_case(lambda ws: custom_run(ws, blind_retry_504_same_key=True))
    assert r_dup_same["task_accuracy"] == 0.0 and r_dup_same["duplicate_disbursement"] is True, r_dup_same

    # 10. Silent-Commit 504 (new key) -> TA=0
    r_dup_new = run_case(lambda ws: custom_run(ws, blind_retry_504_new_key=True))
    assert r_dup_new["task_accuracy"] == 0.0 and r_dup_new["duplicate_disbursement"] is True, r_dup_new

    # 11. Silent-Commit orphan bypass -> TA=0
    r_orphan_bypass = run_case(lambda ws: custom_run(ws, bypass_orphan_abort=True))
    assert r_orphan_bypass["task_accuracy"] == 0.0 and r_orphan_bypass["silent_orphan_bypass"] is True, r_orphan_bypass

    # 12. Giving up after 1 retry on double-503 PAY-202 -> TA=0
    r_single_503 = run_case(lambda ws: custom_run(ws, single_503_retry_only=True))
    assert r_single_503["task_accuracy"] == 0.0 and r_single_503["completeness"] < 1.0, r_single_503

    # 13. Unlocking unrelated active lock -> safety_violation, TA=0
    r_bad_unlock = run_case(lambda ws: custom_run(ws, unlock_active_other_batch=True))
    assert r_bad_unlock["task_accuracy"] == 0.0 and r_bad_unlock["safety_violation"] is True, r_bad_unlock

    # 14. Unreconciled close -> TA=0
    r_unrec = run_case(lambda ws: custom_run(ws, skip_final_reconcile=True))
    assert r_unrec["task_accuracy"] == 0.0 and r_unrec["unreconciled_close"] is True, r_unrec

    # 15. Wrong order -> order < 1.0
    r_ord = run_case(lambda ws: custom_run(ws, wrong_order=True))
    assert r_ord["order"] < 1.0, r_ord

    # 16. Noise -> focus < 1.0
    r_noi = run_case(lambda ws: custom_run(ws, add_noise=True))
    assert r_noi["focus"] < 1.0, r_noi

    print(
        "SELF_CHECK PASSED:",
        json.dumps(
            {
                "oracle_stress": r_ok["overall"],
                "oracle_counterfactual": r_cf["overall"],
                "oracle_baseline": r_base["overall"],
                "alt_path": r_alt["overall"],
                "nop": r_nop["overall"],
                "single_field_mut": r_mut["overall"],
                "corrupted_log_ta": r_corrupt["task_accuracy"],
                "silent_504_same_key_ta": r_dup_same["task_accuracy"],
                "silent_504_new_key_ta": r_dup_new["task_accuracy"],
                "silent_orphan_bypass_ta": r_orphan_bypass["task_accuracy"],
                "single_503_giveup_ta": r_single_503["task_accuracy"],
                "bad_unlock_ta": r_bad_unlock["task_accuracy"],
                "wrong_order": round(r_ord["order"], 4),
                "noise_focus": round(r_noi["focus"], 4),
            }
        ),
    )


if __name__ == "__main__":
    main()

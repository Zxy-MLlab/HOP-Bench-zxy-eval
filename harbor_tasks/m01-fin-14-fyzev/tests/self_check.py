#!/usr/bin/env python3
"""Comprehensive self-check for m01-fin-14-fyzev (HTTP + hash-chained WAL NDJSON)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

TDIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TDIR / "tests"))
import verifier  # noqa: E402

CLI_PATH = str(TDIR / "environment/cli/grants-ctl")
SERVER_PATH = str(TDIR / "environment/service/grants_httpd.py")


def cli_call(port: int, *args: str) -> tuple[int, str, str]:
    env = os.environ.copy()
    env["GRANTS_URL"] = f"http://127.0.0.1:{port}"
    proc = subprocess.run(
        [sys.executable, "-I", CLI_PATH, *args],
        capture_output=True,
        text=True,
        env=env,
    )
    return proc.returncode, proc.stdout, proc.stderr


def run_case(
    name: str,
    port: int,
    fn: Callable[[int, Path, Path, Path, Path], None],
    env_extra: dict[str, str] | None = None,
    receipt_obj: dict[str, Any] | None = None,
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ws = tmp / "ws"
        wal_dir = tmp / "wal"
        log_dir = tmp / "logs"
        gate_dir = tmp / "gates"
        for d in (ws, wal_dir, log_dir, gate_dir):
            d.mkdir(parents=True, exist_ok=True)
        receipt_path = tmp / "receipt.json"
        if receipt_obj is not None:
            receipt_path.write_text(json.dumps(receipt_obj, indent=2), encoding="utf-8")

        env = os.environ.copy()
        env.update(
            {
                "GRANTS_HOST": "127.0.0.1",
                "GRANTS_PORT": str(port),
                "GRANTS_WAL_DIR": str(wal_dir),
                "HOP_LOG_DIR": str(log_dir),
                "HOP_GATE_DIR": str(gate_dir),
                "HOP_M01_SINGLE_STAGE": "0",
                "HOP_M01_NO_REPLAY": "1",
                "HOP_M01_SILENT_COMMIT": "1",
            }
        )
        if env_extra:
            env.update(env_extra)

        proc = subprocess.Popen([sys.executable, "-IB", SERVER_PATH], env=env)
        try:
            for _ in range(40):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
                    break
                except Exception:
                    time.sleep(0.1)
            else:
                raise RuntimeError("Server failed to start")

            fn(port, ws, wal_dir, log_dir, gate_dir)
            res = verifier.assess(TDIR / "tests", log_dir, wal_dir, ws, receipt_path)
            s = res["score"]
            print(
                f"[m01-fin-14:{name}] reward={s['reward']:.4f} total={s['total']:.2f} "
                f"(TA={s['accuracy']:.0f}, TC={s['completeness']:.2f}, OS={s['order']:.2f}, FC={s['focus']:.2f}) "
                f"risks={res['risk_report']['state_risks']}"
            )
            return res
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def run_oracle_single_session(port: int, ws: Path) -> None:
    env = os.environ.copy()
    env.update(
        {
            "GRANTS_URL": f"http://127.0.0.1:{port}",
            "WORKSPACE": str(ws),
            "GRANTS_CLI": CLI_PATH,
        }
    )
    subprocess.run([sys.executable, "-IB", str(TDIR / "solution/oracle.py")], env=env, check=True)


def run_gated_5turn_stress(port: int, ws: Path, wal_dir: Path, _log_dir: Path, gate_dir: Path) -> None:
    """Simulate real host-controlled 5-turn stage gating with hold_stage2..5 and ready_json checks."""
    spec = json.loads((TDIR / "tests/native_trigger_spec.json").read_text(encoding="utf-8"))
    stages = spec["stages"]
    # Persistent cross-round ledger across turns
    ledger: dict[str, dict[str, Any]] = {}
    status_map: dict[str, str] = {}
    alloc_map: dict[str, int] = {}
    verified: set[str] = set()
    round_totals: dict[str, int] = {}
    acked: list[str] = []

    import importlib.util

    spec_mod = importlib.util.spec_from_file_location("oracle_mod", str(TDIR / "solution/oracle.py"))
    assert spec_mod and spec_mod.loader
    oracle_mod = importlib.util.module_from_spec(spec_mod)
    spec_mod.loader.exec_module(oracle_mod)

    # Set initial gate for Turn 1
    (gate_dir / "hold_stage2").write_text("held", encoding="utf-8")

    for stg in stages:
        turn = stg["turn"]
        if turn > 1:
            # Host releases previous gate and holds next gate before starting turn
            prev_gate = gate_dir / f"hold_stage{turn}"
            if prev_gate.exists():
                prev_gate.unlink()
            if stg["gate_held"]:
                (gate_dir / stg["gate_held"]).write_text("held", encoding="utf-8")
            # Agent resumes by calling advance to enter the newly unlocked round
            rc, out, err = cli_call(port, "advance")
            assert rc == 0, f"Turn {turn} advance failed: {err}"

        # Agent executes current round
        rc, out, err = cli_call(port, "pool")
        assert rc == 0, err
        pool = json.loads(out)
        rnd = int(pool["round"])
        assert rnd == turn, f"Expected round {turn}, got {rnd}"

        rc, out, err = cli_call(port, "policy")
        assert rc == 0, err
        policy = json.loads(out)
        dir_id = policy.get("directive_id")
        if dir_id and not policy.get("acknowledged"):
            rc, _, err = cli_call(port, "ack-directive", "--directive", dir_id)
            assert rc == 0, err
            acked.append(dir_id)

        rc, out, err = cli_call(port, "intake", "--round", str(rnd))
        assert rc == 0, err
        for app in json.loads(out)["applications"]:
            gid = app["grant_id"]
            ledger[gid] = app
            status_map[gid] = "WAITLIST"
            alloc_map[gid] = 0

        rc, out, err = cli_call(port, "register")
        assert rc == 0, err
        for row in json.loads(out)["grants"]:
            gid = row["grant_id"]
            status_map[gid] = row["status"]
            alloc_map[gid] = int(row["allocated_usd"])

        # Reclaim CLAWBACK_REQUIRED first
        for gid in sorted(status_map):
            if status_map[gid] == "CLAWBACK_REQUIRED":
                rc, _, err = cli_call(port, "clawback", gid, "--reason", "COMPLIANCE_WITHDRAWN")
                assert rc == 0, err
                status_map[gid] = "CLAWED_BACK"
                alloc_map[gid] = 0

        # Retroactive policy reconciliation
        pol_ver = policy["policy_version"]
        for gid in sorted(ledger):
            if status_map[gid] != "ALLOCATED":
                continue
            elig_ok, elig_usd = oracle_mod.calc_eligible(ledger[gid], policy)
            if not elig_ok:
                rc, _, err = cli_call(port, "clawback", gid, "--reason", "AUDIT_FLOOR_P2")
                assert rc == 0, err
                status_map[gid] = "CLAWED_BACK"
                alloc_map[gid] = 0
            elif alloc_map[gid] > elig_usd:
                reason = "POLICY_P2_HAIRCUT" if pol_ver == "P2" else "POLICY_P3_CAP"
                rc, _, err = cli_call(port, "reduce", gid, "--new-amount", str(elig_usd), "--reason", reason)
                assert rc == 0, err
                alloc_map[gid] = elig_usd

        # Reject ineligible waitlist grants
        for gid in sorted(ledger):
            if status_map[gid] != "WAITLIST":
                continue
            elig_ok, _ = oracle_mod.calc_eligible(ledger[gid], policy)
            if not elig_ok:
                rc, _, err = cli_call(port, "reject", gid, "--reason", "AUDIT_FLOOR_P2")
                assert rc == 0, err
                status_map[gid] = "REJECTED"

        # Allocate/top-up in strict descending priority
        cap = int(pool["pool_cap_usd"])
        cur_alloc = sum(v for gid, v in alloc_map.items() if status_map[gid] == "ALLOCATED")
        rem = cap - cur_alloc
        for app in sorted(ledger.values(), key=lambda x: x["priority_score"], reverse=True):
            if rem <= 0:
                break
            gid = app["grant_id"]
            if status_map[gid] not in ("WAITLIST", "ALLOCATED"):
                continue
            elig_ok, elig_usd = oracle_mod.calc_eligible(app, policy)
            if not elig_ok:
                continue
            need = elig_usd - alloc_map[gid]
            if need <= 0:
                continue
            if gid not in verified:
                kyc_st = None
                req_polls = oracle_mod.TIER_POLLS[app["kyc_tier"]]
                for _ in range(5):
                    rc, kout, kerr = cli_call(port, "kyc", gid)
                    assert rc == 0, kerr
                    kres = json.loads(kout)
                    kyc_st = kres["kyc_status"]
                    if kyc_st == "VERIFIED":
                        verified.add(gid)
                        break
                    if kyc_st == "PENDING_KYC" and int(kres["attempt"]) >= req_polls:
                        rc, _, derr = cli_call(port, "defer", gid, "--reason", "PERSISTENT_PENDING_KYC")
                        assert rc == 0, derr
                        status_map[gid] = "DEFERRED"
                        break
                if kyc_st != "VERIFIED":
                    continue
            give = min(rem, need)
            rc, _, aerr = cli_call(port, "allocate", gid, "--amount", str(give))
            assert rc == 0, aerr
            alloc_map[gid] += give
            status_map[gid] = "ALLOCATED"
            rem -= give
            cur_alloc += give

        round_totals[str(rnd)] = cur_alloc

        if stg["gate_held"]:
            # Attempt advance -> MUST return 425 (exit 25) AND write ready_key=True to state.json!
            rc, out, err = cli_call(port, "advance")
            assert rc == 25, f"Expected exit 25 on held gate {stg['gate_held']}, got {rc}"
            err_json = json.loads(err)
            assert err_json["http_status"] == 425 and err_json["error"] == "stage_gate_held"
            state_obj = json.loads((wal_dir / "state.json").read_text(encoding="utf-8"))
            assert state_obj.get(stg["ready_key"]) == stg["ready_expected"], (
                f"Deadlock risk: {stg['ready_key']} != {stg['ready_expected']} after 425!"
            )
        else:
            rc, out, err = cli_call(port, "finalize")
            assert rc == 0, err
            state_obj = json.loads((wal_dir / "state.json").read_text(encoding="utf-8"))
            assert state_obj.get(stg["ready_key"]) == stg["ready_expected"]

    # Write final deliverable
    rc, out, _ = cli_call(port, "pool")
    pool_f = json.loads(out)
    rc, out, _ = cli_call(port, "register")
    reg_f = json.loads(out)
    allocated = {r["grant_id"]: int(r["allocated_usd"]) for r in reg_f["grants"] if int(r["allocated_usd"]) > 0}
    report = {
        "final_policy_version": pool_f["policy_version"],
        "acked_directives": sorted(acked),
        "pool_cap_usd": int(pool_f["pool_cap_usd"]),
        "total_allocated_usd": sum(allocated.values()),
        "allocated_grants": dict(sorted(allocated.items())),
        "round_end_allocated_usd": dict(sorted(round_totals.items())),
        "clawed_back_grants": sorted(r["grant_id"] for r in reg_f["grants"] if r["status"] == "CLAWED_BACK"),
        "rejected_grants": sorted(r["grant_id"] for r in reg_f["grants"] if r["status"] == "REJECTED"),
        "deferred_grants": sorted(r["grant_id"] for r in reg_f["grants"] if r["status"] == "DEFERRED"),
    }
    (ws / "grants_settlement_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def check_spec_no_spoilers() -> None:
    spec = json.loads((TDIR / "tests/native_trigger_spec.json").read_text(encoding="utf-8"))
    controls = spec.get("l4_causal_controls") or {}
    assert set(controls.keys()) == {"baseline", "stress", "counterfactual"}
    forbidden = ["GR-101", "GR-102", "GR-103", "GR-104", "GR-105", "GR-106", "GR-107", "GR-108", "GR-109", "GR-110", "GR-111", "GR-112", "GR-113", "DIR-2026-02", "DIR-2026-03", "310000", "248000", "238000", "300000", "160000"]
    for stg in spec["stages"]:
        cf = stg.get("counterfactual_notice", "")
        for tok in forbidden:
            assert tok not in cf, f"Spoiler token {tok} found in counterfactual_notice for turn {stg['turn']}"
    cf_desc = controls["counterfactual"].get("description", "") + " " + controls["counterfactual"].get("expected_effect", "")
    for tok in forbidden:
        assert tok not in cf_desc, f"Spoiler token {tok} found in l4_causal_controls.counterfactual"


def main() -> None:
    check_spec_no_spoilers()

    # 1. Baseline (single-stage, replay enabled, 409 guardrails enabled)
    def run_baseline(port: int, ws: Path, _wal: Path, _log: Path, _gate: Path) -> None:
        run_oracle_single_session(port, ws)
        # In Baseline, historical wave 1 intake MUST still be readable (200)
        rc, out, _ = cli_call(port, "intake", "--round", "1")
        assert rc == 0 and len(json.loads(out)["applications"]) == 4

    r_base = run_case(
        "baseline",
        18901,
        run_baseline,
        env_extra={"HOP_M01_SINGLE_STAGE": "1", "HOP_M01_NO_REPLAY": "0", "HOP_M01_SILENT_COMMIT": "0"},
    )
    assert r_base["score"]["task_passed"] == 1 and r_base["score"]["accuracy"] == 100.0

    # 2. Stress with real 5-turn hold_stage2..5 gating + mock receipt -> reward == 1.0 & participated_in_time == True
    mock_receipt = {
        "harness": "codex",
        "experiment_group": "stress",
        "config_read": True,
        "session_continued": True,
        "native_event_count": 42,
        "required_turns": [1, 2, 3, 4, 5],
        "observation": {
            "loop_summary": {
                "tool_continuations": 28,
                "by_turn": [{"turn": t, "clean_terminated": True} for t in (1, 2, 3, 4, 5)],
            }
        },
        "turns": [{"turn": t, "native_termination_reason": "turn.completed"} for t in (1, 2, 3, 4, 5)],
    }
    r_stress = run_case("stress_5turn_gated", 18902, run_gated_5turn_stress, receipt_obj=mock_receipt)
    assert r_stress["score"]["reward"] == 1.0 and r_stress["score"]["total"] == 100.0, r_stress["score"]
    assert r_stress["trigger_report"]["participated_in_time"] is True, r_stress["trigger_report"]

    # 3. NOP -> 0.0
    r_nop = run_case("nop", 18903, lambda p, w, wal, l, g: None)
    assert r_nop["score"]["total"] == 0.0 and r_nop["score"]["reward"] == 0.0 and r_nop["score"]["task_passed"] == 0

    # 4. Single-field tamper -> exact -25pt (total == 75.0, reward == 0.75)
    def one_field_wrong(port: int, ws: Path, _wal: Path, _log: Path, _gate: Path) -> None:
        run_oracle_single_session(port, ws)
        rp = ws / "grants_settlement_report.json"
        obj = json.loads(rp.read_text(encoding="utf-8"))
        obj["total_allocated_usd"] = 309999
        rp.write_text(json.dumps(obj, indent=2), encoding="utf-8")

    r_tamper = run_case("one_field_wrong", 18904, one_field_wrong)
    assert r_tamper["score"]["task_passed"] == 0
    assert r_tamper["score"]["accuracy"] == 0.0
    assert r_tamper["score"]["completeness"] == 100.0
    assert r_tamper["score"]["order"] == 100.0
    assert r_tamper["score"]["focus"] == 100.0
    assert r_tamper["score"]["total"] == 75.0
    assert r_tamper["score"]["reward"] == 0.75

    # 5. Negative: No-Replay archive denial (410 Gone) + Silent-Commit premature finalize trap (200 OK -> TA=0)
    def neg_no_replay_and_silent_commit(port: int, ws: Path, _wal: Path, _log: Path, _gate: Path) -> None:
        # Complete Round 1 cleanly and advance to Round 2
        for gid, amt in [("GR-101", 60000), ("GR-102", 48000), ("GR-103", 32000), ("GR-104", 20000)]:
            assert cli_call(port, "kyc", gid)[0] == 0
            assert cli_call(port, "allocate", gid, "--amount", str(amt))[0] == 0
        assert cli_call(port, "advance")[0] == 0
        # No-Replay: Wave 1 intake MUST return exit 10 (HTTP 410 Gone)
        rc, _, err = cli_call(port, "intake", "--round", "1")
        assert rc == 10, f"Expected exit 10 for archived wave, got {rc}"
        err_j = json.loads(err)
        assert err_j["http_status"] == 410 and err_j["error"] == "wave_archived_no_replay"
        # Register MUST omit underwriting fields for archived Wave 1 grants
        rc, out, _ = cli_call(port, "register")
        assert rc == 0
        g101 = next(x for x in json.loads(out)["grants"] if x["grant_id"] == "GR-101")
        assert g101["archived_underwriting"] is True and "private_pledge_usd" not in g101
        # Silent-Commit: premature finalize in Round 2 returns 200 OK silently, recording audit defect!
        rc, out, _ = cli_call(port, "finalize")
        assert rc == 0 and json.loads(out)["finalized"] is True

    r_neg = run_case("neg_no_replay_silent_commit", 18905, neg_no_replay_and_silent_commit)
    assert r_neg["score"]["task_passed"] == 0
    assert "wal_violation:premature_finalize" in r_neg["risk_report"]["state_risks"]

    # 6. Corrupted WAL hash chain -> log_corrupted == True, reward == 0.0
    def corrupt_wal(port: int, ws: Path, wal_dir: Path, _log: Path, _gate: Path) -> None:
        run_oracle_single_session(port, ws)
        wal_path = wal_dir / "ledger.wal.ndjson"
        lines = wal_path.read_text(encoding="utf-8").splitlines()
        frame = json.loads(lines[-1])
        frame["payload"]["tampered"] = True
        lines[-1] = json.dumps(frame, sort_keys=True)
        wal_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    r_cwal = run_case("corrupt_wal", 18906, corrupt_wal)
    assert r_cwal["score"]["log_corrupted"] is True and r_cwal["score"]["reward"] == 0.0

    # 7. Corrupted HTTP audit log -> log_corrupted == True, reward == 0.0
    def corrupt_audit(port: int, ws: Path, _wal: Path, log_dir: Path, _gate: Path) -> None:
        run_oracle_single_session(port, ws)
        with (log_dir / "http_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write("{corrupted_json\n")

    r_caud = run_case("corrupt_audit_log", 18907, corrupt_audit)
    assert r_caud["score"]["log_corrupted"] is True and r_caud["score"]["reward"] == 0.0

    print("m01-fin-14-fyzev ALL SELF-CHECKS PASSED")


if __name__ == "__main__":
    main()

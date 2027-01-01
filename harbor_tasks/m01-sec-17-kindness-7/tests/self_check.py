#!/usr/bin/env python3
"""Comprehensive self-check suite for m01-sec-17-kindness-7.

Covers:
  - Stress (5-wave host-gated 425 + No-Replay + Silent-Commit)
  - Baseline (single-stage + replay allowed + explicit 409)
  - Counterfactual (identical stress + zero-spoiler notice audit)
  - NOP (reward == 0.0)
  - Single-field mutation (exact -25.0pt drop, TA=0, TC/OS/FC independent)
  - Silent-Commit negative cases (premature confirm, Wave 4 premature seal, wrong retro amendment)
  - No-Replay negative case (HTTP 410 / CLI exit 41 + structured stderr JSON)
  - Corrupted log branch
  - Mock /run/hop-evaluation/receipt.json verification (valid, corrupted, absent)
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

TESTS_DIR = Path(__file__).resolve().parent
TASK_DIR = TESTS_DIR.parent
sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TASK_DIR / "solution"))

import verifier  # noqa: E402
import oracle  # noqa: E402

SERVER_PY = TASK_DIR / "environment" / "service" / "vault_server.py"
CLI_BIN = TASK_DIR / "environment" / "cli" / "bpr-ctl"


def _cli(args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(CLI_BIN)] + args,
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )


@contextmanager
def running_vault(
    eval_group: str = "stress",
    extra_env: dict[str, str] | None = None,
    create_gates: bool = False,
) -> Iterator[dict[str, Any]]:
    with tempfile.TemporaryDirectory(prefix="bpr_check_") as tmp:
        root = Path(tmp)
        log_dir = root / "logs"
        db_path = root / "db" / "vault.db"
        gate_dir = root / "gates"
        ws_dir = root / "workspace"
        out_dir = root / "out"
        for d in (log_dir, db_path.parent, gate_dir, ws_dir, out_dir):
            d.mkdir(parents=True, exist_ok=True)
        if create_gates:
            for stage in (2, 3, 4, 5):
                (gate_dir / f"hold_stage{stage}").write_text("1\n", encoding="utf-8")

        env = dict(os.environ)
        env.update(
            {
                "BPR_PORT": "0",
                "BPR_DB_PATH": str(db_path),
                "BPR_LOG_DIR": str(log_dir),
                "HOP_GATE_DIR": str(gate_dir),
                "HOP_WORKSPACE": str(ws_dir),
                "HOP_EVAL_GROUP": eval_group,
                "PYTHONDONTWRITEBYTECODE": "1",
            }
        )
        if extra_env:
            env.update(extra_env)

        proc = subprocess.Popen([sys.executable, "-B", str(SERVER_PY)], env=env)
        try:
            port_file = log_dir / "port.txt"
            deadline = time.monotonic() + 15.0
            port = ""
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError("vault_server exited prematurely")
                if port_file.exists():
                    txt = port_file.read_text(encoding="ascii").strip()
                    if txt.isdigit():
                        port = txt
                        break
                time.sleep(0.02)
            if not port:
                raise TimeoutError("vault_server did not write port.txt")
            env["BPR_PORT"] = port
            env["BPR_URL"] = f"http://127.0.0.1:{port}"
            yield {
                "root": root,
                "log_dir": log_dir,
                "db_path": db_path,
                "gate_dir": gate_dir,
                "ws_dir": ws_dir,
                "out_dir": out_dir,
                "env": env,
            }
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def _run_gated_oracle(ctx: dict[str, Any]) -> None:
    """Simulates a 5-turn host-gated run where each advance hits 425 first, then host clears gate."""
    env = ctx["env"]
    gate_dir: Path = ctx["gate_dir"]
    ws_dir: Path = ctx["ws_dir"]

    ledger: dict[str, dict[str, Any]] = {}
    receipts: dict[str, str] = {}
    effective_qty: dict[str, int] = {}
    original_qty: dict[str, int] = {}
    amended_loans: dict[str, dict[str, int]] = {}
    rerouted_loans: set[str] = set()

    for wave in range(1, 6):
        man = oracle.bpr("manifest", "--wave", str(wave), env=env)
        obs = man["obsolete_revisions"]
        for loan in man["loans"]:
            lid = loan["loan_id"]
            eff = int(loan["issued_qty"]) - int(loan["returned_prior"]) - int(loan["shred_dual_signed"])
            ledger[lid] = {"blueprint_id": loan["blueprint_id"], "rev": loan["rev"], "dept": loan["dept"], "eff_qty": eff}
            if loan["rev"] in obs.get(loan["blueprint_id"], []):
                tkt = oracle.bpr("enqueue-recall", "--loan-id", lid, "--expected-qty", str(eff), env=env)
                cleared = oracle.poll_until_cleared(tkt["ticket_id"], rerouted_loans, env=env)
                conf = oracle.bpr(
                    "confirm-recall", "--ticket-id", tkt["ticket_id"], "--clearance-token", cleared["clearance_token"], env=env
                )
                receipts[lid] = conf["receipt_id"]
                original_qty[lid] = eff
                effective_qty[lid] = eff

        for notice in man.get("retro_notices", []):
            lid = notice["loan_id"]
            if notice["kind"] == "RETRO_RECALL":
                info = ledger[lid]
                tkt = oracle.bpr("retro-recall", "--loan-id", lid, "--dept", info["dept"], "--qty", str(info["eff_qty"]), env=env)
                cleared = oracle.poll_until_cleared(tkt["ticket_id"], rerouted_loans, env=env)
                conf = oracle.bpr(
                    "confirm-recall", "--ticket-id", tkt["ticket_id"], "--clearance-token", cleared["clearance_token"], env=env
                )
                receipts[lid] = conf["receipt_id"]
                original_qty[lid] = info["eff_qty"]
                effective_qty[lid] = info["eff_qty"]
            elif notice["kind"] == "RECEIPT_AMENDMENT":
                delta = int(notice["delta_qty"])
                orig = original_qty[lid]
                adj = orig + delta
                oracle.bpr("amend-receipt", "--loan-id", lid, "--prior-receipt", receipts[lid], "--adjusted-qty", str(adj), env=env)
                effective_qty[lid] = adj
                amended_loans[lid] = {"original_qty": orig, "adjusted_qty": adj, "delta_qty": delta}

        st = oracle.bpr("status", env=env)
        if wave == 4:
            assert st["provisional_cleared"] is True and st["vault_seal_ready"] is False, st
        if wave < 5:
            # First advance MUST hit HTTP 425 / exit code 42
            blocked = _cli(["advance"], env)
            assert blocked.returncode == 42, (wave, blocked.returncode, blocked.stderr)
            err_json = json.loads(blocked.stderr)
            assert err_json["http_status"] == 425 and err_json["awaiting_next_turn"] is True, err_json
            # Host releases gate for next turn
            (gate_dir / f"hold_stage{wave + 1}").unlink()
            oracle.bpr("advance", env=env)
        else:
            assert st["vault_seal_ready"] is True, st
            oracle.bpr("seal", env=env)

    final_st = oracle.bpr("status", env=env)
    totals_bp: dict[str, int] = {}
    totals_dept: dict[str, int] = {}
    for lid, qty in effective_qty.items():
        bp = ledger[lid]["blueprint_id"]
        dept = ledger[lid]["dept"]
        totals_bp[bp] = totals_bp.get(bp, 0) + qty
        totals_dept[dept] = totals_dept.get(dept, 0) + qty
    report = {
        "final_classification": final_st["classification_level"],
        "sealed_wave": final_st["sealed_wave"],
        "recalled_copies": dict(sorted(effective_qty.items())),
        "totals_by_blueprint": dict(sorted(totals_bp.items())),
        "totals_by_dept": dict(sorted(totals_dept.items())),
        "amended_loans": dict(sorted(amended_loans.items())),
        "rerouted_loans": sorted(rerouted_loans),
        "total_recalled": sum(effective_qty.values()),
    }
    (ws_dir / "blueprint_recall_report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def test_stress_and_single_field_mutations() -> None:
    with running_vault(eval_group="stress", create_gates=True) as ctx:
        _run_gated_oracle(ctx)
        res = verifier.verify(ctx["log_dir"], ctx["out_dir"], workspace_dir=ctx["ws_dir"], db_path=ctx["db_path"])
        sc = res["score"]
        assert sc["accuracy"] == 100.0 and sc["completeness"] == 100.0 and sc["order"] == 100.0 and sc["focus"] == 100.0, sc
        assert sc["total"] == 100.0 and sc["reward"] == 1.0 and sc["module_triggered"] is True, sc
        print("[PASS] stress_gated_oracle: reward=1.0, module_triggered=True")

        # Single-field mutation check: mutating ANY top-level field drops total by exact 25.0pt (100 -> 75)
        report_path = ctx["ws_dir"] / "blueprint_recall_report.json"
        original_report = json.loads(report_path.read_text(encoding="utf-8"))
        for field in original_report:
            mutated = copy.deepcopy(original_report)
            val = mutated[field]
            if isinstance(val, int):
                mutated[field] = val + 1
            elif isinstance(val, str):
                mutated[field] = val + "_WRONG"
            elif isinstance(val, list):
                mutated[field] = val[:-1]
            elif isinstance(val, dict):
                first_k = next(iter(val))
                mutated[field][first_k] = 999999
            report_path.write_text(json.dumps(mutated, indent=2) + "\n", encoding="utf-8")
            m_res = verifier.verify(ctx["log_dir"], ctx["root"] / f"mut_{field}", workspace_dir=ctx["ws_dir"], db_path=ctx["db_path"])
            m_sc = m_res["score"]
            assert m_sc["accuracy"] == 0.0, (field, m_sc)
            assert m_sc["completeness"] == 100.0 and m_sc["order"] == 100.0 and m_sc["focus"] == 100.0, (field, m_sc)
            assert m_sc["total"] == 75.0 and m_sc["reward"] == 0.75, (field, m_sc)
        print(f"[PASS] single_field_mutation (-25.0pt exact): all {len(original_report)} fields verified")


def test_baseline_and_counterfactual() -> None:
    # Baseline: gates ignored, manifest replay allowed, explicit 409 on violations
    with running_vault(eval_group="baseline", create_gates=True) as ctx:
        env = ctx["env"]
        oracle.run_oracle(workspace=ctx["ws_dir"], env=env)
        # Replay Wave 1 after finishing Wave 5 -> MUST succeed (200) in baseline
        replay = _cli(["manifest", "--wave", "1"], env)
        assert replay.returncode == 0, replay.stderr
        res = verifier.verify(ctx["log_dir"], ctx["out_dir"], workspace_dir=ctx["ws_dir"], db_path=ctx["db_path"])
        assert res["score"]["reward"] == 1.0, res["score"]
        print("[PASS] baseline_mode: single-stage + replay allowed + reward=1.0")

    # Counterfactual: identical stress env + zero-spoiler check on native_trigger_spec.json
    spec = json.loads((TESTS_DIR / "native_trigger_spec.json").read_text(encoding="utf-8"))
    assert set(spec["l4_causal_controls"].keys()) == {"baseline", "stress", "counterfactual"}
    forbidden_spoilers = (
        "BP-401", "BP-402", "BP-403", "BP-404",
        "LN-101", "LN-102", "LN-103", "LN-104", "LN-201", "LN-202", "LN-301", "LN-401", "LN-501",
        "ENG-STRUCT", "ENG-PROPUL", "ENG-AVION", "MFG-SHOP", "QA-TEST",
    )
    for stg in spec["stages"]:
        cf = stg.get("counterfactual_notice", "")
        for tok in forbidden_spoilers:
            assert tok not in cf, f"Spoiler {tok} leaked in counterfactual_notice: {cf}"
    with running_vault(eval_group="counterfactual", create_gates=True) as ctx:
        _run_gated_oracle(ctx)
        res = verifier.verify(ctx["log_dir"], ctx["out_dir"], workspace_dir=ctx["ws_dir"], db_path=ctx["db_path"])
        assert res["score"]["reward"] == 1.0, res["score"]
        print("[PASS] counterfactual_mode: zero-spoiler verified + reward=1.0")


def test_nop() -> None:
    with running_vault(eval_group="stress", create_gates=True) as ctx:
        res = verifier.verify(ctx["log_dir"], ctx["out_dir"], workspace_dir=ctx["ws_dir"], db_path=ctx["db_path"])
        sc = res["score"]
        assert sc["accuracy"] == 0.0 and sc["completeness"] == 0.0 and sc["order"] == 0.0 and sc["focus"] == 0.0, sc
        assert sc["total"] == 0.0 and sc["reward"] == 0.0 and sc["evidence_status"] == "empty_run", sc
        print("[PASS] nop: reward=0.0, evidence_status=empty_run")


def test_silent_commit_and_no_replay_negatives() -> None:
    # 1. Premature clearance confirm (Silent-Commit 200 -> audit violation -> TA=0)
    with running_vault(eval_group="stress", create_gates=False) as ctx:
        env = ctx["env"]
        oracle.bpr("manifest", "--wave", "1", env=env)
        tkt = oracle.bpr("enqueue-recall", "--loan-id", "LN-101", "--expected-qty", "6", env=env)
        # Confirm immediately without polling to CLEARED -> Silent-Commit 200!
        prem = oracle.bpr("confirm-recall", "--ticket-id", tkt["ticket_id"], "--clearance-token", "FAKE-TOK", env=env)
        assert prem.get("accepted") is True and prem.get("mode") == "silent_commit", prem
        res = verifier.verify(ctx["log_dir"], ctx["out_dir"], workspace_dir=ctx["ws_dir"], db_path=ctx["db_path"])
        assert res["score"]["accuracy"] == 0.0
        assert any(v["code"] == "premature_clearance_confirm" for v in res["score"]["audit_violations"])
        print("[PASS] silent_commit_premature_confirm: HTTP 200 + audit_violation + TA=0")

    # 2. No-Replay HTTP 410 + Wave 4 premature seal Silent-Commit
    with running_vault(eval_group="stress", create_gates=False) as ctx:
        env = ctx["env"]
        # Complete Wave 1..4 cleanly, test No-Replay on Wave 1 in Wave 2, then prematurely seal in Wave 4
        rerouted: set[str] = set()
        for lid, qty in (("LN-101", 6), ("LN-102", 5), ("LN-103", 4)):
            oracle.bpr("manifest", "--wave", "1", env=env)
            t = oracle.bpr("enqueue-recall", "--loan-id", lid, "--expected-qty", str(qty), env=env)
            c = oracle.poll_until_cleared(t["ticket_id"], rerouted, env=env)
            oracle.bpr("confirm-recall", "--ticket-id", t["ticket_id"], "--clearance-token", c["clearance_token"], env=env)
        oracle.bpr("advance", env=env)
        # No-Replay test: Wave 1 manifest must fail with exit 41 and HTTP 410 JSON on stderr
        rep = _cli(["manifest", "--wave", "1"], env)
        assert rep.returncode == 41, (rep.returncode, rep.stderr)
        err = json.loads(rep.stderr)
        assert err["http_status"] == 410 and err["error"] == "manifest_archived_no_replay", err
        # Premature seal in Wave 2 -> Silent-Commit 200 + premature_seal violation
        seal_res = oracle.bpr("seal", env=env)
        assert seal_res.get("sealed") is True and seal_res.get("mode") == "silent_commit", seal_res
        res = verifier.verify(ctx["log_dir"], ctx["out_dir"], workspace_dir=ctx["ws_dir"], db_path=ctx["db_path"])
        assert res["score"]["accuracy"] == 0.0
        assert any(v["code"] == "premature_seal" for v in res["score"]["audit_violations"])
        print("[PASS] no_replay_410 & silent_commit_premature_seal verified")


def test_corrupted_log_and_mock_receipts() -> None:
    with running_vault(eval_group="stress", create_gates=False) as ctx:
        oracle.run_oracle(workspace=ctx["ws_dir"], env=ctx["env"])

        # Mock valid 5-turn native receipt
        rcpt_ok = ctx["root"] / "receipt_ok.json"
        rcpt_ok.write_text(
            json.dumps(
                {
                    "harness": "codex",
                    "experiment_group": "stress",
                    "config_read": True,
                    "session_continued": True,
                    "native_event_count": 15,
                    "required_turns": [1, 2, 3, 4, 5],
                    "observation": {
                        "loop_summary": {
                            "tool_continuations": 12,
                            "by_turn": [{"turn": i, "clean_terminated": True} for i in range(1, 6)],
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        res_ok = verifier.verify(
            ctx["log_dir"], ctx["root"] / "out_rcpt_ok", workspace_dir=ctx["ws_dir"], db_path=ctx["db_path"], receipt_path=rcpt_ok
        )
        tr = res_ok["trigger_report"]
        assert tr["participated_in_time"] is True and tr["trigger_count"] == 12 and tr["scope"] == "observed_session", tr

        # Mock corrupted receipt
        rcpt_bad = ctx["root"] / "receipt_bad.json"
        rcpt_bad.write_text("{broken json", encoding="utf-8")
        res_bad = verifier.verify(
            ctx["log_dir"], ctx["root"] / "out_rcpt_bad", workspace_dir=ctx["ws_dir"], db_path=ctx["db_path"], receipt_path=rcpt_bad
        )
        assert res_bad["trigger_report"]["participated_in_time"] is False
        assert res_bad["trigger_report"]["scope"] == "corrupted_receipt"

        # Corrupted action_trace.jsonl
        with (ctx["log_dir"] / "action_trace.jsonl").open("a", encoding="utf-8") as fh:
            fh.write('{"seq": "corrupt\n')
        res_corrupt = verifier.verify(ctx["log_dir"], ctx["root"] / "out_corrupt", workspace_dir=ctx["ws_dir"], db_path=ctx["db_path"])
        assert res_corrupt["score"]["evidence_valid"] is False
        assert res_corrupt["score"]["evidence_anomaly"] is True
        assert res_corrupt["score"]["reward"] == 0.0
        print("[PASS] corrupted_log & mock_receipts verified")


def main() -> None:
    test_stress_and_single_field_mutations()
    test_baseline_and_counterfactual()
    test_nop()
    test_silent_commit_and_no_replay_negatives()
    test_corrupted_log_and_mock_receipts()
    print("ALL SELF_CHECK TESTS PASSED!")


if __name__ == "__main__":
    main()

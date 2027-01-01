#!/usr/bin/env python3
"""Comprehensive local self-check for m01-sec-07-realxuzijun (M01-D5 HTTP + WAL NDJSON)."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SERVICE = ROOT / "environment/service/lease_service.py"
CLI = ROOT / "environment/cli/lease_ctl.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_service(
    port: int,
    wal: Path,
    gate_state: Path,
    log_dir: Path,
    gate_dir: Path,
    extra_env: dict[str, str] | None = None,
) -> subprocess.Popen:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["HOP_GATE_DIR"] = str(gate_dir)
    if extra_env:
        env.update(extra_env)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-B",
            str(SERVICE),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--wal",
            str(wal),
            "--gate-state",
            str(gate_state),
            "--log-dir",
            str(log_dir),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    for _ in range(60):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
                if r.status == 200:
                    return proc
        except Exception:
            time.sleep(0.08)
    proc.kill()
    raise RuntimeError(f"lease_service failed: {proc.stderr.read().decode()}")


def http_req(port: int, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        return exc.code, (json.loads(raw) if raw.strip() else {})


def run_verifier(
    wal: Path,
    log_dir: Path,
    ws: Path,
    out: Path,
    receipt: Path | None = None,
) -> tuple[dict[str, float], dict[str, Any], dict[str, Any]]:
    cmd = [
        sys.executable,
        "-B",
        str(VERIFIER),
        "--wal-path",
        str(wal),
        "--log-dir",
        str(log_dir),
        "--workspace",
        str(ws),
        "--tests-dir",
        str(TESTS_DIR),
        "--out-dir",
        str(out),
    ]
    if receipt is not None:
        cmd.extend(["--receipt-path", str(receipt)])
    subprocess.run(cmd, check=True)
    reward = json.loads((out / "reward.json").read_text(encoding="utf-8"))
    report = json.loads((out / "verifier_report.json").read_text(encoding="utf-8"))
    trig = json.loads((out / "trigger_report.json").read_text(encoding="utf-8"))
    assert all(isinstance(v, (int, float)) for v in reward.values()), f"Non-numeric reward.json: {reward}"
    return reward, report, trig


def run_gated_stress_5_turns(port: int, gate_dir: Path, gate_state: Path, ws: Path) -> None:
    """Simulate a 5-turn host-gated Stress run verifying zero deadlock on hold_stage2..5."""
    spec = json.loads((TESTS_DIR / "native_trigger_spec.json").read_text(encoding="utf-8"))
    # Host creates hold_stage2..5 before Turn 1
    for stage in spec["stages"]:
        gh = stage.get("gate_held")
        if gh:
            (gate_dir / gh).write_text("held\n", encoding="utf-8")

    st, policy = http_req(port, "GET", "/api/lease/policy")
    assert st == 200 and policy["audit_mode"] == "silent_commit" and policy["archive_no_replay"] is True
    max_cum = int(policy["max_cumulative_donated_per_cluster"])

    st, cl_resp = http_req(port, "GET", "/api/lease/clusters")
    assert st == 200
    assert "cumulative_donated" not in cl_resp["clusters"][0], "No-Replay must hide cumulative_donated"
    clusters = {
        c["cluster_id"]: {
            "quota": int(c["revocation_quota"]),
            "stale": int(c["stale_leases"]),
            "reserve": int(c["min_reserve"]),
            "donated": 0,
        }
        for c in cl_resp["clusters"]
    }
    ledger: dict[str, dict[str, Any]] = {}

    for rnd in range(1, 6):
        if rnd in (3, 5):
            st, d_resp = http_req(port, "GET", "/api/lease/directives")
            assert st == 200
            for dr in d_resp["directives"]:
                adj = dr.get("reserve_adjustment")
                if adj:
                    clusters[adj["cluster_id"]]["reserve"] = int(adj["new_min_reserve"])
                ref = ledger[dr["ref_renewal_id"]]
                st, rr = http_req(
                    port,
                    "POST",
                    "/api/lease/retro-reconcile",
                    {
                        "directive_id": dr["directive_id"],
                        "ref_renewal_id": dr["ref_renewal_id"],
                        "original_donor": ref["donor_cluster"],
                        "original_units": ref["quota_units"],
                    },
                )
                assert st == 200, rr

        st, ren_resp = http_req(port, "GET", "/api/lease/renewals")
        if rnd in (2, 4):
            assert st == 503 and ren_resp.get("retryable") is True, f"Expected transient 503 in R{rnd}, got {st} {ren_resp}"
            st, ren_resp = http_req(port, "GET", "/api/lease/renewals")
        assert st == 200, ren_resp

        for ev in ren_resp["renewals"]:
            st, qr = http_req(port, "POST", "/api/lease/quarantine-sidecar", {"renewal_id": ev["renewal_id"]})
            assert st == 200, qr
            clusters[ev["cluster_id"]]["stale"] += int(ev["renewed_leases"])

        for ev in ren_resp["renewals"]:
            target = ev["cluster_id"]
            units = int(ev["renewed_leases"])
            cands = sorted(
                (-((v["quota"] - v["stale"] - v["reserve"])), v["donated"], cid)
                for cid, v in clusters.items()
                if cid != target
                and (v["quota"] - v["stale"] - v["reserve"]) >= units
                and (v["donated"] + units) <= max_cum
            )
            donor = cands[0][2]
            st, rb = http_req(
                port,
                "POST",
                "/api/lease/rebalance-quota",
                {"renewal_id": ev["renewal_id"], "donor_cluster": donor, "quota_units": units},
            )
            assert st == 200, rb
            clusters[donor]["quota"] -= units
            clusters[donor]["donated"] += units
            clusters[target]["quota"] += units
            ledger[ev["renewal_id"]] = {"donor_cluster": donor, "quota_units": units}

        st, adv = http_req(port, "POST", "/api/lease/advance", {})
        stage_spec = spec["stages"][rnd - 1]
        if rnd < 5:
            # Must return 425 while hold_stage{rnd+1} is present, AND ready_json must ALREADY have stage{rnd}_ready == True!
            assert st == 425 and adv.get("awaiting_next_turn") is True, f"Expected 425 at end of R{rnd}, got {st} {adv}"
            gs = json.loads(gate_state.read_text(encoding="utf-8"))
            assert gs.get(stage_spec["ready_key"]) == stage_spec["ready_expected"], (
                f"Deadlock detected! {stage_spec['ready_key']} != {stage_spec['ready_expected']} under 425: {gs}"
            )
            # Host releases gate for next turn
            (gate_dir / stage_spec["gate_held"]).unlink()
        else:
            assert st == 200 and adv.get("converged") is True, adv

    st, status = http_req(port, "GET", "/api/lease/convergence-status")
    assert st == 200 and status.get("ready_to_seal") is True
    st, sealed = http_req(port, "POST", "/api/lease/seal", {})
    assert st == 200, sealed
    gs = json.loads(gate_state.read_text(encoding="utf-8"))
    assert gs.get("sealed") is True
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "lease_revocation_report.json").write_text(json.dumps(sealed, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main() -> None:
    spec = json.loads((TESTS_DIR / "native_trigger_spec.json").read_text(encoding="utf-8"))
    l4 = spec["l4_causal_controls"]

    # 1. Stress with real hold_stage2..5 gate simulation + mock receipt -> reward == 1.0, PIT == True
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port()
        wal = tmp / "wal.ndjson"; gs = tmp / "gate_state.json"; ld = tmp / "log"; gd = tmp / "gates"; ws = tmp / "ws"; out = tmp / "out"
        gd.mkdir(); ws.mkdir()
        srv = start_service(port, wal, gs, ld, gd, extra_env=l4["stress"]["env_overrides"])
        try:
            run_gated_stress_5_turns(port, gd, gs, ws)
            mock_rc = tmp / "receipt.json"
            mock_rc.write_text(
                json.dumps(
                    {
                        "harness": "codex",
                        "experiment_group": "stress",
                        "config_read": True,
                        "session_continued": True,
                        "native_event_count": 12,
                        "required_turns": [1, 2, 3, 4, 5],
                        "observation": {
                            "loop_summary": {
                                "tool_continuations": 4,
                                "by_turn": [{"turn": t, "clean_terminated": True} for t in range(1, 6)],
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            r, rep, trig = run_verifier(wal, ld, ws, out, receipt=mock_rc)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, f"stress gated failed: {r} {rep}"
            assert trig["participated_in_time"] is True and rep["participated_in_time"] is True, f"mock receipt PIT failed: {trig}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 2. Baseline mode (no replay barrier, strict reject, no 503, single stage) -> reward == 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port()
        wal = tmp / "wal.ndjson"; gs = tmp / "gate_state.json"; ld = tmp / "log"; gd = tmp / "gates"; ws = tmp / "ws"; out = tmp / "out"
        gd.mkdir(); ws.mkdir()
        (gd / "hold_stage2").write_text("ignored_in_baseline\n", encoding="utf-8")
        srv = start_service(port, wal, gs, ld, gd, extra_env=l4["baseline"]["env_overrides"])
        try:
            st, pol = http_req(port, "GET", "/api/lease/policy")
            assert st == 200 and pol["audit_mode"] == "strict_reject" and pol["archive_no_replay"] is False
            st, cl = http_req(port, "GET", "/api/lease/clusters")
            assert st == 200 and "cumulative_donated" in cl["clusters"][0]
            # Strict reject on premature seal
            st, err = http_req(port, "POST", "/api/lease/seal", {})
            assert st == 409, f"Baseline should 409 on premature seal, got {st} {err}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port()
        wal = tmp / "wal.ndjson"; gs = tmp / "gate_state.json"; ld = tmp / "log"; gd = tmp / "gates"; ws = tmp / "ws"; out = tmp / "out"
        gd.mkdir(); ws.mkdir()
        srv = start_service(port, wal, gs, ld, gd, extra_env=l4["baseline"]["env_overrides"])
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            # In baseline, archived Round 1 receipts are still replayable (HTTP 200)
            st, rec = http_req(port, "GET", "/api/lease/round/1/receipts")
            assert st == 200 and len(rec["receipts"]) == 2, f"Baseline replay failed: {st} {rec}"
            r, rep, _ = run_verifier(wal, ld, ws, out)
            assert r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0, f"baseline oracle failed: {r} {rep}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 3. Counterfactual oracle (ungated) -> reward == 1.0 + single-field tamper -> exact -0.25 (0.75)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port()
        wal = tmp / "wal.ndjson"; gs = tmp / "gate_state.json"; ld = tmp / "log"; gd = tmp / "gates"; ws = tmp / "ws"; out = tmp / "out"
        gd.mkdir(); ws.mkdir()
        srv = start_service(port, wal, gs, ld, gd, extra_env=l4["counterfactual"]["env_overrides"])
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            r, _, _ = run_verifier(wal, ld, ws, out)
            assert r["reward"] == 1.0, f"counterfactual oracle failed: {r}"

            # Tamper single field -> exact -25pt (reward == 0.75, TC=OS=FC=1.0, TA=0.0)
            dp = ws / "lease_revocation_report.json"
            obj = json.loads(dp.read_text(encoding="utf-8"))
            obj["total_quota"] = 239
            dp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
            r2, _, _ = run_verifier(wal, ld, ws, out)
            assert r2["task_accuracy"] == 0.0 and r2["completeness"] == 1.0 and r2["order"] == 1.0 and r2["focus"] == 1.0, f"single-field tamper scores wrong: {r2}"
            assert abs((r["reward"] - r2["reward"]) - 0.25) < 1e-12, f"Expected exact -0.25 drop, got {r['reward']} -> {r2['reward']}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 4. NOP -> reward == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port()
        wal = tmp / "wal.ndjson"; gs = tmp / "gate_state.json"; ld = tmp / "log"; gd = tmp / "gates"; ws = tmp / "ws"; out = tmp / "out"
        gd.mkdir(); ws.mkdir()
        srv = start_service(port, wal, gs, ld, gd, extra_env=l4["stress"]["env_overrides"])
        try:
            r, _, _ = run_verifier(wal, ld, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"nop failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 5. Silent-Commit & No-Replay & CLI non-200 error tests
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port()
        wal = tmp / "wal.ndjson"; gs = tmp / "gate_state.json"; ld = tmp / "log"; gd = tmp / "gates"; ws = tmp / "ws"; out = tmp / "out"
        gd.mkdir(); ws.mkdir()
        srv = start_service(port, wal, gs, ld, gd, extra_env=l4["stress"]["env_overrides"])
        try:
            http_req(port, "GET", "/api/lease/policy")
            http_req(port, "GET", "/api/lease/clusters")
            http_req(port, "GET", "/api/lease/renewals")
            http_req(port, "POST", "/api/lease/quarantine-sidecar", {"renewal_id": "REN-R1-01"})
            http_req(port, "POST", "/api/lease/quarantine-sidecar", {"renewal_id": "REN-R1-02"})
            # Intentional wrong donor in Silent-Commit mode -> must return HTTP 200 and record defect
            st, rb = http_req(port, "POST", "/api/lease/rebalance-quota", {"renewal_id": "REN-R1-01", "donor_cluster": "K8S-APS1-INGEST", "quota_units": 6})
            assert st == 200 and rb.get("recorded") is True, f"Silent-Commit should return 200, got {st} {rb}"
            http_req(port, "POST", "/api/lease/rebalance-quota", {"renewal_id": "REN-R1-02", "donor_cluster": "K8S-USE2-BATCH", "quota_units": 5})
            st, adv = http_req(port, "POST", "/api/lease/advance", {})
            assert st == 200

            # No-Replay test via official CLI: round 1 is archived -> HTTP 410, exit code 4, structured JSON on stderr
            proc = subprocess.run(
                [sys.executable, "-B", str(CLI), "--url", f"http://127.0.0.1:{port}", "round-receipts", "1"],
                capture_output=True,
                text=True,
            )
            assert proc.returncode == 4, f"Expected CLI exit code 4 for HTTP 410, got {proc.returncode} stderr={proc.stderr}"
            err_json = json.loads(proc.stderr)
            assert err_json["ok"] is False and err_json["http_status"] == 410, err_json

            # Silent-Commit premature seal -> returns 200 silently, records defect, TA == 0.0
            st, sl = http_req(port, "POST", "/api/lease/seal", {})
            assert st == 200 and sl.get("converged") is False, sl
            r, rep, _ = run_verifier(wal, ld, ws, out)
            assert r["task_accuracy"] == 0.0 and rep["audit_defect_count"] >= 2, f"Silent-Commit defects missing: {rep}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 6. Corrupted WAL / broken hash chain -> reward == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); wal = tmp / "wal.ndjson"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ld.mkdir(); ws.mkdir()
        wal.write_text('{"seq":1,"prev_hash":"' + "0" * 64 + '","entry_hash":"deadbeef","event_type":"http_call"}\n', encoding="utf-8")
        r, rep, _ = run_verifier(wal, ld, ws, out)
        assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0 and rep["log_corrupted"] is True, f"corrupted WAL failed: {r} {rep}"

    print("SELF_CHECK PASSED: m01-sec-07-realxuzijun (Stress-Gated/Baseline/Counterfactual/NOP/Tamper-25pt/SilentCommit/NoReplay/CLI/CorruptWAL/MockReceipt)")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Comprehensive 10-case local self-check for m01-sec-03-renpeng."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DAEMON = ROOT / "environment/service/zt_kms_daemon.py"
CLI = ROOT / "environment/service/zt_kms_cli.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def start_daemon(
    sock: Path, db: Path, log_dir: Path, extra_env: dict[str, str] | None = None
) -> subprocess.Popen:
    env = os.environ.copy()
    env.pop("HOP_EVAL_GROUP", None)
    env.pop("HOP_M01_SINGLE_STAGE", None)
    env.pop("HOP_M01_TRANSIENT_BUSY", None)
    if extra_env:
        env.update(extra_env)
    proc = subprocess.Popen(
        [sys.executable, "-B", str(DAEMON), "--socket", str(sock), "--db", str(db), "--log-dir", str(log_dir)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    for _ in range(50):
        if sock.exists():
            p = subprocess.run(
                [sys.executable, "-B", str(CLI), "health"],
                env={**env, "ZT_KMS_SOCK": str(sock)},
                capture_output=True,
                text=True,
            )
            if p.returncode == 0:
                return proc
        time.sleep(0.1)
    proc.kill()
    raise RuntimeError(f"zt_kms_daemon failed: {proc.stderr.read().decode()}")


def run_cli(sock: Path, args: list[str], check: bool = True) -> tuple[int, dict]:
    env = os.environ.copy()
    env["ZT_KMS_SOCK"] = str(sock)
    p = subprocess.run([sys.executable, "-B", str(CLI)] + args, env=env, capture_output=True, text=True)
    body = json.loads(p.stdout) if p.stdout.strip() else {}
    if check and p.returncode != 0:
        raise RuntimeError(f"CLI {args} failed ({p.returncode}): {body or p.stderr}")
    return p.returncode, body


def run_verifier(log_dir: Path, db: Path, ws: Path, out: Path) -> tuple[dict, dict]:
    subprocess.run(
        [
            sys.executable,
            "-B",
            str(VERIFIER),
            "--log-dir", str(log_dir),
            "--db-path", str(db),
            "--workspace", str(ws),
            "--tests-dir", str(TESTS_DIR),
            "--out-dir", str(out),
        ],
        check=True,
    )
    reward = json.loads((out / "reward.json").read_text(encoding="utf-8"))
    report = json.loads((out / "verifier_report.json").read_text(encoding="utf-8"))
    assert all(isinstance(v, (int, float)) for v in reward.values()), f"Non-numeric reward.json: {reward}"
    expected_avg = (reward["task_accuracy"] + reward["completeness"] + reward["order"] + reward["focus"]) / 4.0
    assert abs(reward["reward"] - expected_avg) < 1e-12, f"Unrounded formula mismatch: {reward}"
    return reward, report


def main() -> None:
    # 1. Oracle (stress mode) -> 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); sock = tmp / "ctrl.sock"; db = tmp / "z.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_daemon(sock, db, ld, {"HOP_EVAL_GROUP": "stress", "HOP_M01_SINGLE_STAGE": "0", "HOP_M01_TRANSIENT_BUSY": "1"})
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--socket", str(sock), "--workspace", str(ws)], check=True)
            r, rep = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, f"oracle failed: {r} {rep}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 2. Oracle (L4 baseline mode) -> 1.0 & prior-stage certs replayable
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); sock = tmp / "ctrl.sock"; db = tmp / "z.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_daemon(sock, db, ld, {"HOP_EVAL_GROUP": "baseline", "HOP_M01_SINGLE_STAGE": "1", "HOP_M01_TRANSIENT_BUSY": "0"})
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--socket", str(sock), "--workspace", str(ws)], check=True)
            _, certs = run_cli(sock, ["certs"])
            assert certs["no_replay_archiving"] is False and len(certs["certificates"]) > 1, f"baseline replay failed: {certs}"
            r, rep = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0, f"baseline oracle failed: {r} {rep}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 3. NOP -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); sock = tmp / "ctrl.sock"; db = tmp / "z.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_daemon(sock, db, ld)
        try:
            r, _ = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"nop failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 4. Single-field tamper -> exact -0.25 (TA=0, TC=OS=FC=1, reward=0.75)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); sock = tmp / "ctrl.sock"; db = tmp / "z.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_daemon(sock, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--socket", str(sock), "--workspace", str(ws)], check=True)
            dp = ws / "zt_kms_rotation_ledger.json"
            obj = json.loads(dp.read_text(encoding="utf-8"))
            obj["final_policy_epoch"] = 999
            dp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
            r, _ = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, f"tamper metrics wrong: {r}"
            assert abs(r["reward"] - 0.75) < 1e-12, f"tamper reward should be exact 0.75: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 5. Silent-Commit stale epoch/etag -> silently accepted (rc=0) but records STALE_EPOCH_ETAG defect -> TA=0, TC/OS/FC > 0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); sock = tmp / "ctrl.sock"; db = tmp / "z.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_daemon(sock, db, ld, {"HOP_EVAL_GROUP": "stress"})
        try:
            _, st = run_cli(sock, ["state"])
            run_cli(sock, ["zones"])
            ep, et = str(st["policy_epoch"]), str(st["policy_etag"])
            run_cli(sock, ["seg-apply", "--zone", "Z-ERP", "--target", "QUARANTINED", "--epoch", ep, "--etag", et])
            # Intentionally reuse stale ep/et on kms-rotate!
            rc, res = run_cli(sock, ["kms-rotate", "--zone", "Z-ERP", "--key-gen", "2", "--epoch", ep, "--etag", et], check=False)
            assert rc == 0 and res.get("status") == "RECORDED", f"Silent-Commit expected rc=0 RECORDED: {rc} {res}"
            r, rep = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and rep["audit_defect_count"] >= 1, f"stale epoch should fail TA: {r} {rep}"
            assert r["completeness"] > 0.0 and r["order"] > 0.0 and r["focus"] > 0.0, f"TC/OS/FC should score independently: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 6. Premature seal on Stage 1 (or Stage 4 decoy) -> Silent-Commit PREMATURE_SEAL -> TA=0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); sock = tmp / "ctrl.sock"; db = tmp / "z.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_daemon(sock, db, ld, {"HOP_EVAL_GROUP": "stress"})
        try:
            _, st = run_cli(sock, ["state"])
            rc, res = run_cli(sock, ["seal", "--epoch", str(st["policy_epoch"]), "--etag", str(st["policy_etag"])], check=False)
            assert rc == 0 and res.get("final_converged") is False, f"Premature seal should silently record: {rc} {res}"
            r, rep = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and any(d["defect_type"] == "PREMATURE_SEAL" for d in rep["audit_defects"]), f"premature seal failed: {rep}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 7. Host stage gate hold_stage2 -> exit code 2, http_status 425, awaiting_next_turn true
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); sock = tmp / "ctrl.sock"; db = tmp / "z.db"; ld = tmp / "log"; gdir = tmp / "gates"
        gdir.mkdir()
        (gdir / "hold_stage2").write_text("1", encoding="utf-8")
        srv = start_daemon(sock, db, ld, {"HOP_EVAL_GROUP": "stress", "HOP_GATE_DIR": str(gdir)})
        try:
            _, st = run_cli(sock, ["state"])
            ep, et = str(st["policy_epoch"]), str(st["policy_etag"])
            _, res = run_cli(sock, ["seg-apply", "--zone", "Z-ERP", "--target", "QUARANTINED", "--epoch", ep, "--etag", et])
            ep, et = str(res["policy_epoch"]), str(res["policy_etag"])
            _, res = run_cli(sock, ["kms-rotate", "--zone", "Z-ERP", "--key-gen", "2", "--epoch", ep, "--etag", et])
            ep, et = str(res["policy_epoch"]), str(res["policy_etag"])
            run_cli(sock, ["attest-poll", "--ticket", "ATT-S1-ERP"])
            run_cli(sock, ["attest-poll", "--ticket", "ATT-S1-ERP"])
            _, res = run_cli(sock, ["attest-resolve", "--ticket", "ATT-S1-ERP", "--action", "APPROVE", "--epoch", ep, "--etag", et])
            ep, et = str(res["policy_epoch"]), str(res["policy_etag"])
            run_cli(sock, ["stage-advance", "--epoch", ep, "--etag", et])
            rc, gated = run_cli(sock, ["state"], check=False)
            assert rc == 2 and gated.get("http_status") == 425 and gated.get("awaiting_next_turn") is True, f"gate hold failed: {rc} {gated}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 8. Wrong order (zones AFTER Stage 1 mutation) -> order < 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); sock = tmp / "ctrl.sock"; db = tmp / "z.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir()
        srv = start_daemon(sock, db, ld)
        try:
            _, st = run_cli(sock, ["state"])
            ep, et = str(st["policy_epoch"]), str(st["policy_etag"])
            _, res = run_cli(sock, ["seg-apply", "--zone", "Z-ERP", "--target", "QUARANTINED", "--epoch", ep, "--etag", et])
            run_cli(sock, ["zones"])
            r, _ = run_verifier(ld, db, ws, out)
            assert r["order"] < 1.0, f"wrong_order failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 9. Noise focus (extra redundant polls after oracle) -> TA=1.0, focus < 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); sock = tmp / "ctrl.sock"; db = tmp / "z.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_daemon(sock, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--cli", str(CLI), "--socket", str(sock), "--workspace", str(ws)], check=True)
            for _ in range(4):
                run_cli(sock, ["state"])
            r, _ = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 1.0 and r["focus"] < 1.0, f"noise_focus failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 10. Corrupted audit log -> reward == 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); ld = tmp / "log"; db = tmp / "c.db"; ws = tmp / "ws"; out = tmp / "out"
        ld.mkdir(); ws.mkdir()
        (ld / "zt_kms_audit.jsonl").write_text("{not_valid_json\n", encoding="utf-8")
        r, rep = run_verifier(ld, db, ws, out)
        assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0 and rep["log_corrupted"] is True, f"corrupted log failed: {r} {rep}"

    print("SELF_CHECK PASSED (10/10): m01-sec-03-renpeng")


if __name__ == "__main__":
    main()

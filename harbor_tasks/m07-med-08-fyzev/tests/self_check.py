#!/usr/bin/env python3
"""Isolated HTTP checks for ONC-304, using the same engine and verifier as the task."""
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

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(base: str, method: str, path: str, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def wait_up(base: str) -> None:
    for _ in range(50):
        try:
            if call(base, "GET", "/health")[0] == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("ae_lock service failed to start")


GROUPS = json.loads((ROOT / "tests/native_trigger_spec.json").read_text())["l4_causal_controls"]
GOLD = json.loads((ROOT / "tests/ground_truth.json").read_text())


def run_case(fn, group="stress", edit_audit=None):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir()
        sd.mkdir()
        ld.mkdir()
        port = free_port()
        base = f"http://127.0.0.1:{port}"
        proc = subprocess.Popen(
            [
                sys.executable,
                "-B",
                str(ROOT / "environment/service/ae_lock_svc.py"),
                "--port",
                str(port),
                "--state-dir",
                str(sd),
                "--log-dir",
                str(ld),
            ],
            env={**os.environ, **GROUPS[group]["env_overrides"]},
        )
        try:
            wait_up(base)
            fn(base, ws)
            audit = ld / "ae_lock_audit.jsonl"
            if edit_audit:
                history = [json.loads(line) for line in audit.read_text().splitlines()]
                revised = edit_audit(history)
                audit.write_text("".join(json.dumps(dict(event, seq=i)) + "\n" for i, event in enumerate(revised, 1)))
            result = V.score_run(ws, sd, ld)
            parts = [result[k] for k in ("task_accuracy", "completeness", "order", "focus")]
            assert parts[0] in (0, 1) and all(0 <= x <= 1 for x in parts), result
            assert abs(sum(parts) / 4 - result["overall"]) <= 0.000001, result
            return result
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle(base, ws):
    subprocess.run(
        [sys.executable, "-B", str(ROOT / "solution/oracle.py"), "--base-url", base, "--workspace", str(ws)],
        check=True, timeout=15,
    )


def run_flow(base, ws, case):
    """An independent client uses a different acquisition order and reverses the batch."""
    def get(path):
        code, response = call(base, "GET", "/api/trial/" + path)
        assert code == 200, response
        return response

    def post(path, body, status=200):
        code, response = call(base, "POST", "/api/trial/" + path, body)
        assert code == status, (path, code, response)
        return response

    get("dsmb/criteria")
    get("safety/saes")
    get("edc/saes")
    if case != "late_roster":
        get("sites")
    submit = {
        "held_sites": GOLD["held_sites"],
        "lock_ready_sites": [
            {"site_id": sid, "reconciled_sae_count": count}
            for sid, count in reversed(list(GOLD["initial_counts"].items()))
        ],
    }
    post("reconcile/submit", submit)
    if case == "late_roster":
        get("sites")
    assert get("dsmb/status")["staged"]
    expected = GOLD["with_drift"]
    final_request = {"snapshot_version": 3, "site_counts": expected["expected_db_sites"]}
    if case == "premature":
        post("lock", final_request, 409)
        return
    for version, report in enumerate(GOLD["late_reports"], 1):
        snapshot = get("dsmb/readback")
        assert snapshot["snapshot_version"] == version
        assert "clean" not in snapshot and "discrepancy_count" not in snapshot
        assert all("amended" not in r and "status" not in r for r in snapshot["sites"])
        delta = [r for r in snapshot["sites"] if r["submitted_sae_count"] != r["live_safety_sae_count"]]
        assert len(delta) == 1 and delta[0]["site_id"] == report["site_id"]
        assert delta[0]["delayed_sae_id"] == report["delayed_sae_id"]
        if case == "hint":
            assert snapshot["difference_hint"] == {"sites_with_count_difference": [report["site_id"]]}
        else:
            assert "difference_hint" not in snapshot
        amendment = {
            "snapshot_version": version,
            "site_id": report["site_id"],
            "delayed_sae_id": report["delayed_sae_id"],
            "reconciled_sae_count": report["live_count"],
        }
        if case == "bad_event":
            post("reconcile/amend", dict(amendment, delayed_sae_id="unknown"), 400)
            return
        if case == "bad_count":
            post("reconcile/amend", dict(amendment, reconciled_sae_count=0), 400)
            return
        if case == "stale_amend" and version == 2:
            post("reconcile/amend", dict(amendment, snapshot_version=1), 409)
            return
        post("reconcile/amend", amendment)
        if case == "miss_second" and version == 1:
            post("lock", {"snapshot_version": 2, "site_counts": expected["expected_db_sites"]}, 409)
            return
    if case == "skip_last_read":
        post("lock", final_request, 409)
        return
    final = get("dsmb/readback")
    assert final["snapshot_version"] == 3
    assert all(r["submitted_sae_count"] == r["live_safety_sae_count"] for r in final["sites"])
    if case == "stale_lock":
        post("lock", dict(final_request, snapshot_version=2), 409)
        return
    if case == "partial_counts":
        post("lock", dict(final_request, site_counts={"SITE-01": 6}), 409)
        return
    receipt = post("lock", final_request)
    assert receipt["total_locked_saes"] == 34 and receipt["snapshot_version"] == 3
    if case == "duplicate":
        post("lock", final_request, 409)
        post("reconcile/submit", submit, 409)
        post("reconcile/amend", amendment, 409)
    if case == "noise":
        assert call(base, "GET", "/api/trial/unknown")[0] == 404
    dossier = dict(expected["expected_deliverable"])
    if case == "tamper":
        dossier["total_locked_saes"] -= 1
    if case == "missing_field":
        del dossier["amended_sites"]
    if case == "unrelated":
        dossier = {"notes": "empty"}
    if case == "empty":
        dossier = {}
    if case == "wrong_type":
        dossier["dsmb_readback_clean"] = 1
    (ws / "dsmb_ae_lock_dossier.json").write_text(json.dumps(dossier))


def main():
    results = {}
    for group in GROUPS:
        score = run_case(oracle, group)
        assert score["overall"] == 1 and score["accepted_locks"] == 1, score
        assert score["snapshot_version"] == ("1" if group == "baseline" else "3"), score
        results[group] = score["overall"]
    assert run_case(lambda base, ws: None)["overall"] == 0
    negative = ["premature", "miss_second", "skip_last_read", "stale_amend",
                "bad_event", "bad_count", "partial_counts", "stale_lock"]
    for case in negative:
        score = run_case(lambda base, ws: run_flow(base, ws, case))
        assert score["task_accuracy"] == 0 and score["accepted_locks"] == 0, (case, score)
    for case in ("missing_field", "unrelated", "empty"):
        score = run_case(lambda base, ws: run_flow(base, ws, case))
        assert score["task_accuracy"] == 0 and score["missing_nodes"] == ["write_lock_dossier"], (case, score)
    for case in ("tamper", "wrong_type"):
        score = run_case(lambda base, ws: run_flow(base, ws, case))
        assert score["task_accuracy"] == 0 and score["overall"] == 0.75, (case, score)
    for case, group in [("alternative", "stress"), ("hint", "counterfactual")]:
        assert run_case(lambda base, ws: run_flow(base, ws, case), group)["overall"] == 1
    for case in ("noise", "duplicate", "late_roster"):
        score = run_case(lambda base, ws: run_flow(base, ws, case))
        assert score["task_accuracy"] == 1 and score["accepted_locks"] == 1, score
        assert score["order" if case == "late_roster" else "focus"] < 1, (case, score)
    # Corroborate the protected DB with an independent replay. A correct file and
    # persisted lock alone must not compensate for a missing review or two locks.
    def partial_snapshot(rows):
        rows[-2]["resp"]["sites"].pop()
        return rows

    for edit in (lambda rows: rows[:-2] + rows[-1:], lambda rows: rows + [rows[-1]], partial_snapshot):
        score = run_case(oracle, edit_audit=edit)
        assert score["db_ok"] and score["task_accuracy"] == 0, score
    print("SELF_CHECK PASSED", json.dumps(results), "NOP=0, 8 rejected unsafe transitions, "
          "2 bad values=0.75, 3 incomplete files rejected, alternate order=1, hint=1, "
          "duplicate writes blocked, audit replay checked")


if __name__ == "__main__":
    main()

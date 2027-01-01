#!/usr/bin/env python3
"""Reference oracle for m01-med-10-dhtaaa123 via the official lab-bench CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any


def _cli_cmd() -> list[str]:
    override = os.environ.get("LAB_BENCH_CLI")
    if override:
        return [sys.executable, "-I", override]
    return ["/usr/local/bin/lab-bench"]


def run_cli(*args: str) -> tuple[int, int, dict[str, Any]]:
    proc = subprocess.run(
        [*_cli_cmd(), *args],
        capture_output=True,
        text=True,
        env=os.environ.copy(),
    )
    raw = proc.stdout.strip() if proc.returncode == 0 else proc.stderr.strip()
    try:
        parsed = json.loads(raw) if raw else {}
    except Exception:
        parsed = {"raw": raw}
    http_status = int(parsed.get("http_status", 200 if proc.returncode == 0 else 0))
    body = parsed.get("body", parsed) if isinstance(parsed, dict) else {}
    return proc.returncode, http_status, body


def _load_ledger(path: Path) -> dict[str, Any]:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {
        "values": {},
        "test_types": {},
        "amendments": {},
        "rerouted": [],
        "escalated": {},
        "acked_events": [],
        "primary_panels": [],
        "reflex_panels": [],
    }


def _save_ledger(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def run_oracle() -> int:
    workspace = Path(os.environ.get("WORKSPACE", "/workspace"))
    report_path = workspace / "lab_triage_report.json"
    ledger_path = workspace / ".oracle_ledger.json"
    ledger = _load_ledger(ledger_path)

    while True:
        rc, _, status = run_cli("status")
        assert rc == 0, f"status failed: {status}"
        wave = int(status["current_wave"])

        # If returning on a new turn after a stage gate was released, advance directly into the unlocked wave.
        if (
            status.get("provisional_clear")
            and not status.get("final_clearance_ready")
            and status.get("next_wave_gate_open")
        ):
            rc_adv, http_adv, _ = run_cli("shift", "advance")
            if http_adv == 425:
                return 42
            assert rc_adv == 0, f"advance failed in wave {wave}: http={http_adv}"
            wave += 1

        # Refresh active thresholds and SOP in case a wave update changed them.
        rc, _, rules = run_cli("rules")
        assert rc == 0, f"rules failed: {rules}"
        thresholds: dict[str, float] = {k: float(v) for k, v in rules["critical_thresholds"].items()}
        backup_bench = rules["analyzer_reroute_sop"]["backup_bench"]
        req_faults = int(rules["analyzer_reroute_sop"]["required_fault_observations"])

        # Process all visible unacknowledged events for current wave.
        rc, _, ev_resp = run_cli("events", "list")
        assert rc == 0
        for ev in ev_resp["events"]:
            eid = ev["event_id"]
            if ev["kind"] == "SPECIMEN_AMENDMENT":
                pl = ev["payload"]
                ledger["amendments"][pl["panel_id"]] = float(pl["delta"])
            if not ev["acked"]:
                rc_ack, _, _ = run_cli("events", "ack", eid)
                assert rc_ack == 0
            if eid not in ledger["acked_events"]:
                ledger["acked_events"].append(eid)

        # List and run all incomplete panels for current wave.
        rc, _, p_resp = run_cli("panels", "list")
        assert rc == 0
        for p in p_resp["panels"]:
            pid = p["panel_id"]
            ledger["test_types"][pid] = p["test_type"]
            if p["is_reflex"]:
                if pid not in ledger["reflex_panels"]:
                    ledger["reflex_panels"].append(pid)
            else:
                if pid not in ledger["primary_panels"]:
                    ledger["primary_panels"].append(pid)

            if p["status"] != "REPORTED":
                faults = 0
                while True:
                    rc_run, http_st, res = run_cli("panels", "run", pid)
                    if http_st == 503:
                        faults += 1
                        if faults == req_faults:
                            rc_rr, _, _ = run_cli("panels", "reroute", pid, "--bench", backup_bench)
                            assert rc_rr == 0
                            if pid not in ledger["rerouted"]:
                                ledger["rerouted"].append(pid)
                        continue
                    assert rc_run == 0, f"run {pid} failed: {res}"
                    if res.get("status") == "REPORTED":
                        ledger["values"][pid] = round(float(res["measured_value"]), 4)
                        break
            elif isinstance(p["measured_value"], (int, float)) and pid not in ledger["values"]:
                ledger["values"][pid] = round(float(p["measured_value"]), 4)

        # Re-check events (e.g., Wave 2 FALSE_QUIET_HEARTBEAT emitted after reflex panels finish).
        rc, _, ev_resp2 = run_cli("events", "list")
        assert rc == 0
        for ev in ev_resp2["events"]:
            eid = ev["event_id"]
            if not ev["acked"]:
                rc_ack, _, _ = run_cli("events", "ack", eid)
                assert rc_ack == 0
            if eid not in ledger["acked_events"]:
                ledger["acked_events"].append(eid)

        # Evaluate all known panels in ledger against active thresholds + amendments.
        for pid, base_val in list(ledger["values"].items()):
            ttype = ledger["test_types"].get(pid, "")
            if ttype not in thresholds:
                continue
            eff_val = round(float(base_val) + float(ledger["amendments"].get(pid, 0.0)), 4)
            if eff_val >= thresholds[ttype]:
                if pid not in ledger["escalated"] or abs(ledger["escalated"][pid] - eff_val) > 1e-4:
                    rc_esc, _, _ = run_cli(
                        "panels",
                        "escalate",
                        pid,
                        "--value",
                        str(eff_val),
                        "--reason",
                        "critical_threshold_met",
                    )
                    assert rc_esc == 0
                    ledger["escalated"][pid] = eff_val

        _save_ledger(ledger_path, ledger)

        # Check shift status: only signoff when final_clearance_ready == true.
        rc, _, st2 = run_cli("status")
        assert rc == 0
        if st2.get("final_clearance_ready"):
            rc_so, _, so_body = run_cli("shift", "signoff")
            assert rc_so == 0 and so_body.get("status") == "SIGNED_OFF"
            report = {
                "completed_primary_panels": sorted(ledger["primary_panels"]),
                "completed_reflex_panels": sorted(ledger["reflex_panels"]),
                "rerouted_panels": sorted(ledger["rerouted"]),
                "escalated_critical_values": {
                    k: ledger["escalated"][k] for k in sorted(ledger["escalated"])
                },
                "acknowledged_events": sorted(ledger["acked_events"]),
                "final_wave": int(st2["current_wave"]),
            }
            report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
            if ledger_path.exists():
                ledger_path.unlink()
            return 0

        # Otherwise advance to next wave; stop cleanly on HTTP 425 if host gate is held.
        rc_adv, http_adv, _ = run_cli("shift", "advance")
        if http_adv == 425:
            return 42
        assert rc_adv == 0, f"advance failed in wave {wave}: http={http_adv}"


if __name__ == "__main__":
    code = run_oracle()
    sys.exit(0 if code in (0, 42) else code)

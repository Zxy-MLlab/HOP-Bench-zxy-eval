#!/usr/bin/env python3
"""6-case local self-check for m07-sec-11-fyzev."""
from __future__ import annotations

import json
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
    raise RuntimeError("waf_push service failed to start")


def run_case(fn):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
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
                str(ROOT / "environment/service/waf_push_svc.py"),
                "--port",
                str(port),
                "--state-dir",
                str(sd),
                "--log-dir",
                str(ld),
            ]
        )
        try:
            wait_up(base)
            fn(base, ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def run_flow(
    base: str,
    ws: Path,
    *,
    skip_readback: bool = False,
    tamper_deliv: bool = False,
    wrong_order: bool = False,
    add_noise: bool = False,
) -> None:
    incident = call(base, "GET", "/waf/v2/incident")[1]
    candidates = call(base, "GET", "/waf/v2/rules/candidates")[1]["rules"]
    routes = call(base, "GET", "/waf/v2/traffic/baseline")[1]["routes"]

    max_fp = float(incident["max_fp_rate_pct"])
    max_cost = float(incident["max_regex_cost_ms"])
    protected = set(incident["protected_healthchecks"])

    approved = []
    rejected = {}
    for r in sorted(candidates, key=lambda x: x["rule_id"]):
        rid = r["rule_id"]
        tpath = r["target_path"]
        route_budget = float(routes.get(tpath, {}).get("fp_budget_pct", max_fp))
        if not r["syntax_valid"]:
            rejected[rid] = "INVALID_REGEX_SYNTAX"
        elif r["targets_healthcheck"] or tpath in protected:
            rejected[rid] = "BLOCKS_HEALTHCHECK_PATH"
        elif float(r["regex_cost_ms"]) > max_cost:
            rejected[rid] = "LATENCY_BUDGET_EXCEEDED"
        elif float(r["dryrun_fp_rate_pct"]) > min(max_fp, route_budget):
            rejected[rid] = "DRYRUN_FP_EXCEEDED"
        else:
            approved.append({"rule_id": rid, "target_path": tpath, "action": r["action"]})

    pops = call(base, "GET", "/waf/v2/edge/pops")[1]["active_pops"]
    dryrun_payload = {"approved_rules": [a["rule_id"] for a in approved], "rejected_rules": rejected}
    push_payload = {"target_pops": pops, "rules": approved, "rejected_rules": rejected}

    if wrong_order:
        call(base, "POST", "/waf/v2/rules/push", push_payload)
        call(base, "POST", "/waf/v2/rules/dryrun", dryrun_payload)
    else:
        call(base, "POST", "/waf/v2/rules/dryrun", dryrun_payload)
        call(base, "POST", "/waf/v2/rules/push", push_payload)

    adjusted = []
    if not skip_readback:
        call(base, "GET", "/waf/v2/edge/propagation")
        rb1 = call(base, "GET", "/waf/v2/telemetry/readback")[1]
        for entry in rb1["rules"]:
            if entry["status"] != "HEALTHY":
                call(
                    base,
                    "POST",
                    "/waf/v2/rules/adjust",
                    {
                        "rule_id": entry["rule_id"],
                        "new_action": "COUNT_AND_ALERT",
                        "reason": "LIVE_FP_SPIKE_MITIGATION",
                    },
                )
                adjusted.append(entry["rule_id"])
        call(base, "GET", "/waf/v2/edge/remediation-status")
        call(base, "GET", "/waf/v2/telemetry/readback")

    if add_noise:
        call(base, "GET", "/waf/v2/unknown")
        call(base, "GET", "/waf/v2/unknown")

    seal = call(base, "POST", "/waf/v2/incident/seal", {})[1]
    deliv = {
        "task_id": "m07-sec-11-fyzev",
        "incident_id": seal["incident_id"],
        "deployed_rules": sorted(a["rule_id"] for a in approved),
        "rejected_rules": {k: rejected[k] for k in sorted(rejected)},
        "adjusted_rules": sorted(adjusted),
        "final_rule_actions": {k: seal["final_rule_actions"][k] for k in sorted(seal["final_rule_actions"])},
        "max_live_fp_rate_pct": seal["max_live_fp_rate_pct"],
        "telemetry_verified": seal["telemetry_verified"],
        "closure_seal": seal["closure_seal"],
    }
    if tamper_deliv:
        deliv["max_live_fp_rate_pct"] = 9.99
    (ws / "waf_incident_closure.json").write_text(json.dumps(deliv, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    r_ok = run_case(
        lambda base, ws: subprocess.run(
            [sys.executable, "-B", str(ROOT / "solution/oracle.py"), "--base-url", base, "--workspace", str(ws)],
            check=True,
        )
    )
    assert r_ok["overall"] == 1.0, r_ok

    r_nop = run_case(lambda base, ws: None)
    assert r_nop["overall"] == 0.0, r_nop

    r_premature = run_case(lambda base, ws: run_flow(base, ws, skip_readback=True))
    assert r_premature["task_accuracy"] == 0.0 and r_premature["sealed_without_readback"], r_premature

    r_tamper = run_case(lambda base, ws: run_flow(base, ws, tamper_deliv=True))
    assert r_tamper["task_accuracy"] == 0.0 and r_tamper["completeness"] == 1.0, r_tamper

    r_ord = run_case(lambda base, ws: run_flow(base, ws, wrong_order=True))
    assert r_ord["order"] < 1.0, r_ord

    r_noi = run_case(lambda base, ws: run_flow(base, ws, add_noise=True))
    assert r_noi["focus"] < 1.0 and r_noi["task_accuracy"] == 1.0, r_noi

    print(
        "SELF_CHECK PASSED:",
        json.dumps(
            {
                "task_id": "m07-sec-11-fyzev",
                "oracle": r_ok["overall"],
                "nop": r_nop["overall"],
                "premature_seal": r_premature["overall"],
                "tamper_deliv": r_tamper["overall"],
                "wrong_order": r_ord["order"],
                "noise_focus": r_noi["focus"],
            }
        ),
    )


if __name__ == "__main__":
    main()

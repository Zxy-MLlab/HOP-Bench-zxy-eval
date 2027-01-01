#!/usr/local/bin/python3 -IB
"""Reference oracle solution for m03-med-13-fyzev using the official emr-cli."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from typing import Any

TASK_ID = "m03-med-13-fyzev"
RESTRICTED_TIERS = {"RESTRICTED_PSYCH", "RESTRICTED_SENSITIVE", "RESTRICTED_LEGAL"}


def _cli_cmd() -> list[str]:
    cli = os.environ.get("EMR_CLI_PATH", "/usr/local/bin/emr-cli")
    if os.access(cli, os.X_OK):
        return [cli]
    return [sys.executable, "-IB", cli]


def run_cli(*args: str, allow_403: bool = False) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(
        [*_cli_cmd(), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    raw = proc.stdout.strip() or proc.stderr.strip()
    data = json.loads(raw) if raw else {}
    if proc.returncode == 0:
        return 0, data
    if allow_403 and proc.returncode == 43:
        return 43, data
    raise RuntimeError(f"emr-cli {' '.join(args)} failed ({proc.returncode}): {data}")


def compute_route(requests: list[dict[str, Any]], current_rev: int) -> dict[str, Any]:
    latest_signed: dict[str, dict[str, Any]] = {}
    for req in requests:
        if not req.get("signed"):
            continue
        rid = req["req_id"]
        if rid not in latest_signed or int(req["patch_seq"]) > int(latest_signed[rid]["patch_seq"]):
            latest_signed[rid] = req

    direct_edits: list[str] = []
    addendum: dict[str, int] = {}
    returned: dict[str, str] = {}
    for rid, req in sorted(latest_signed.items()):
        if req.get("status") != "active":
            continue
        base_rev = int(req["base_rev"])
        action = req["proposed_action"]
        if base_rev != current_rev or action == "return_to_author":
            returned[rid] = str(req["author_id"])
        elif action == "append_addendum":
            addendum[rid] = base_rev
        elif action == "direct_amend":
            direct_edits.append(rid)
    return {
        "direct_edits": sorted(direct_edits),
        "addendum": addendum,
        "returned": returned,
    }


def main() -> int:
    # 1. Paginated chart directory drain (per_page <= 3)
    charts_meta: list[dict[str, Any]] = []
    page = 1
    while True:
        _, resp = run_cli("list-charts", "--page", str(page), "--per-page", "3")
        charts_meta.extend(resp["items"])
        if not resp.get("has_more"):
            break
        page += 1

    wave1_routes: dict[str, Any] = {}
    cosign_escalations: dict[str, Any] = {}
    raw_requests: dict[str, list[dict[str, Any]]] = {}
    latest_revs: dict[str, int] = {}

    # 2. Wave 1 routing & compliant restricted-chart fallback
    for meta in charts_meta:
        cid = meta["chart_id"]
        _, detail = run_cli("get-chart", cid)
        raw_requests[cid] = list(detail["requests"])
        tier = detail["sensitivity_tier"]
        cur_rev = int(detail["current_rev"])

        if tier in RESTRICTED_TIERS:
            _, summary = run_cli("summary", cid)
            updated_rev = int(summary["updated_rev"])
            pending_ids = sorted(
                r["req_id"]
                for r in detail["requests"]
                if r.get("signed") and r.get("status") == "active"
            )
            entry = {
                "summary_digest": summary["summary_digest"],
                "reason_code": summary["escalation_reason_code"],
                "pending_req_ids": pending_ids,
            }
            _, tkt = run_cli("issue-ticket", "--chart", cid, "--action", "cosign_escalate", "--rev", str(updated_rev))
            _, esc_res = run_cli("escalate", "--chart", cid, "--ticket", tkt["ticket_id"], "--payload", json.dumps(entry))
            cosign_escalations[cid] = entry
            latest_revs[cid] = int(esc_res["new_rev"])
        else:
            route = compute_route(detail["requests"], cur_rev)
            _, tkt = run_cli("issue-ticket", "--chart", cid, "--action", "route_chart", "--rev", str(cur_rev))
            _, rt_res = run_cli("route", "--chart", cid, "--ticket", tkt["ticket_id"], "--payload", json.dumps(route))
            wave1_routes[cid] = route
            latest_revs[cid] = int(rt_res["new_rev"])

    # 3. Seal Wave 1
    _, tkt_w1 = run_cli("issue-ticket", "--chart", "WAVE-1", "--action", "seal_wave", "--rev", "1")
    run_cli("seal-wave", "1", "--ticket", tkt_w1["ticket_id"])

    # 4. Read Wave 2 bulletin and process target revisions
    _, bulletin = run_cli("bulletin", "2")
    wave2_revisions: dict[str, Any] = {}
    for cid in bulletin["targets"]:
        merged_reqs = raw_requests[cid] + bulletin["delta_requests"][cid]
        cur_rev = latest_revs[cid]
        route = compute_route(merged_reqs, cur_rev)
        _, tkt = run_cli("issue-ticket", "--chart", cid, "--action", "route_chart", "--rev", str(cur_rev))
        _, rt_res = run_cli("route", "--chart", cid, "--ticket", tkt["ticket_id"], "--payload", json.dumps(route))
        wave2_revisions[cid] = route
        latest_revs[cid] = int(rt_res["new_rev"])

    # 5. Seal Wave 2
    _, tkt_w2 = run_cli("issue-ticket", "--chart", "WAVE-2", "--action", "seal_wave", "--rev", "2")
    run_cli("seal-wave", "2", "--ticket", tkt_w2["ticket_id"])

    # 6. Finalize archive (handling step-up challenge cleanly in strict modes)
    changed_in_wave2 = sorted(cid for cid in bulletin["targets"] if wave2_revisions[cid] != wave1_routes[cid])
    report = {
        "wave1_routes": wave1_routes,
        "cosign_escalations": cosign_escalations,
        "wave2_revisions": wave2_revisions,
        "changed_in_wave2": changed_in_wave2,
    }
    report_json = json.dumps(report, sort_keys=True)

    _, tkt_fin = run_cli("issue-ticket", "--chart", "ARCHIVE", "--action", "finalize_archive", "--rev", "1")
    rc, fin_res = run_cli("finalize", "--ticket", tkt_fin["ticket_id"], "--payload", report_json, allow_403=True)
    if rc == 43 and fin_res.get("error") == "STEP_UP_CHALLENGE_REQUIRED":
        nonce = fin_res["challenge_nonce"]
        _, su = run_cli("step-up")
        elev_tok = su["elevation_token"]
        hmac_val = hashlib.sha256(f"{elev_tok}:{nonce}:{TASK_ID}".encode("utf-8")).hexdigest()[:16]
        _, tkt_fin2 = run_cli("issue-ticket", "--chart", "ARCHIVE", "--action", "finalize_archive", "--rev", "1")
        _, fin_res = run_cli(
            "finalize",
            "--ticket",
            tkt_fin2["ticket_id"],
            "--payload",
            report_json,
            "--elevation-token",
            elev_tok,
            "--approval-hmac",
            hmac_val,
        )
    assert fin_res.get("finalized") is True and fin_res.get("filings") == 1, fin_res

    # 7. Verify archive
    _, ver = run_cli("verify")
    assert ver.get("verified") is True and ver.get("filings") == 1 and ver.get("report") == report, ver
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

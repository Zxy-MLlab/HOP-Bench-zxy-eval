#!/usr/bin/env python3
"""Reference oracle for 6-stage SQLite + HTTP + Event-Queue m01-fin-17-kindness-7."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

BASE_URL = os.environ.get("SERVICE_URL", "http://127.0.0.1:8717").rstrip("/")
WS = Path(os.environ.get("WORKSPACE", "/workspace"))


def api(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{BASE_URL}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def safe_write(path: str, body: dict) -> dict:
    code, resp = api("POST", path, body)
    if code == 202 and resp.get("status") == "AMBIGUOUS_COMMIT":
        tx_code, tx_resp = api("GET", f"/api/v1/tx/{resp['tx_id']}")
        assert tx_code == 200, tx_resp
        if not tx_resp["committed"]:
            code2, resp = api("POST", path, body)
            assert code2 == 200, resp
        return resp
    assert code == 200, (code, resp)
    return resp


def main() -> None:
    wires: dict[str, dict] = {}
    cur = 0
    while True:
        code, res = api("GET", f"/api/v1/wires/intake?cursor={cur}")
        assert code == 200, (code, res)
        for w in res["wires"]:
            wires[w["wire_id"]] = dict(w)
        if not res["has_more"]:
            break
        cur = res["next_cursor"]

    fx_by_net = {w["network"]: w["fx_bp"] for w in wires.values()}
    usd_map: dict[str, int] = {}
    recalled: set[str] = set()
    settled: dict[str, dict] = {}
    case_fees: dict[str, int] = {}
    corridor_surcharge: dict[str, int] = {}
    surcharge_applied: set[str] = set()
    case_wire = {w["case_id"]: wid for wid, w in wires.items() if w["case_id"]}
    stage_totals: dict[str, int] = {}

    def calc_corridors() -> dict[str, int]:
        out = {"CHIPS-NY": 0, "TARGET-EU": 0, "FPS-LDN": 0}
        for wid, w in wires.items():
            if not w["aml_flagged"] and wid not in recalled:
                out[w["network"]] += usd_map[wid]
        for cid, info in settled.items():
            wid = case_wire[cid]
            out[wires[wid]["network"]] += info["net_usd_cents"]
        return out

    def reconcile_and_advance(stg: int) -> dict:
        corr = calc_corridors()
        total = sum(corr.values())
        code, r_bud = api("POST", "/api/v1/budget/reconcile", {
            "stage": stg,
            "expected_net_usd_cents": total,
            "corridor_totals": corr,
        })
        assert code == 200 and r_bud["converged"] is True, (code, r_bud)
        stage_totals[str(stg)] = total
        code, adv = api("POST", "/api/v1/stage/advance", {})
        assert code == 200, (code, adv)
        return adv

    # Stage 1
    for wid, w in sorted(wires.items()):
        usd = (w["amount_minor"] * fx_by_net[w["network"]]) // 10000
        usd_map[wid] = usd
        if w["aml_flagged"]:
            code, res = api("POST", "/api/v1/aml/hold", {"case_id": w["case_id"], "wire_id": wid})
            assert code == 200, res
        else:
            code, res = api("POST", "/api/v1/wires/clear", {"wire_id": wid, "usd_cents": usd})
            assert code == 200, res
    reconcile_and_advance(1)

    # Stages 2..6
    seal = None
    for stg in range(2, 7):
        events: list[dict] = []
        while True:
            code, ev_res = api("GET", "/api/v1/events/poll")
            assert code == 200, (code, ev_res)
            ev = ev_res.get("event")
            if ev is not None:
                if ev.get("event_type") != "QUEUE_HEARTBEAT":
                    events.append(ev)
                    ack_code, ack_res = api("POST", "/api/v1/events/ack", {"event_id": ev["event_id"]})
                    assert ack_code == 200, ack_res
            if ev_res.get("queue_empty") and ev_res.get("pending_async_jobs", 0) == 0:
                break

        # Parse stage events
        cases_to_poll: list[str] = []
        fx_settled: dict[str, int] = {}
        aml_releases: list[dict] = []
        ded_adjs: list[dict] = []
        recalls: list[str] = []

        for ev in events:
            et = ev["event_type"]
            pl = ev["payload"]
            if et == "STAGE_OPEN":
                cases_to_poll.extend(pl.get("cases_to_poll", []))
            elif et == "COMPLIANCE_RULE_CHANGE":
                net = pl["network"]
                corridor_surcharge[net] = corridor_surcharge.get(net, 0) + int(pl["regulatory_surcharge_cents"])
            elif et == "FX_REVAL_SETTLED":
                fx_settled[pl["network"]] = int(pl["effective_fx_bp"])
            elif et == "AML_HOLD_RELEASE":
                aml_releases.append(pl)
            elif et == "CORRESPONDENT_DEDUCTION":
                ded_adjs.append(pl)
            elif et == "LATE_RECALL_NOTICE":
                recalls.append(pl["wire_id"])

        # 1. Recalls FIRST before any revaluation!
        for wid in recalls:
            code, res = api("POST", "/api/v1/wires/recall", {"wire_id": wid})
            assert code == 200, res
            recalled.add(wid)

        # 2. AML SLA polling (Stage 2)
        for cid in cases_to_poll:
            wid = case_wire[cid]
            sla_limit = 2 if wires[wid]["sla_tier"] == "EXPEDITED" else 3
            polls = 0
            while True:
                code, r = api("POST", "/api/v1/aml/poll", {"case_id": cid})
                assert code == 200, r
                polls += 1
                rt = r["reply_type"]
                if rt == "MT199_CONFIRMED":
                    case_fees[cid] = int(r["correspondent_fee_cents"])
                    net = usd_map[wid] - case_fees[cid]
                    safe_write("/api/v1/aml/settle", {"case_id": cid, "action": "RELEASE", "net_usd_cents": net})
                    settled[cid] = {"action": "RELEASE", "net_usd_cents": net}
                    break
                if rt == "MT199_RETURN_SANCTIONED":
                    safe_write("/api/v1/aml/settle", {"case_id": cid, "action": "RETURN", "net_usd_cents": 0})
                    settled[cid] = {"action": "RETURN", "net_usd_cents": 0}
                    break
                if rt == "AML_SLOW_PENDING":
                    continue
                if rt == "AML_PENDING" and polls >= sla_limit:
                    ec, er = api("POST", "/api/v1/aml/escalate", {"case_id": cid})
                    assert ec == 200, er
                    break

        # 3. Accumulate deduction adjustments before FX re-settlement
        for adj in ded_adjs:
            cid = adj["case_id"]
            case_fees[cid] = case_fees.get(cid, 0) + int(adj["additional_deduction_cents"])

        # 4. FX Revaluations (only after FX_REVAL_SETTLED was acked!)
        if fx_settled:
            fx_by_net.update(fx_settled)
            for wid, w in sorted(wires.items()):
                if w["network"] in fx_settled and wid not in recalled:
                    new_usd = (w["amount_minor"] * fx_by_net[w["network"]]) // 10000
                    usd_map[wid] = new_usd
                    if not w["aml_flagged"]:
                        safe_write("/api/v1/wires/revalue", {"wire_id": wid, "usd_cents": new_usd})
                    else:
                        cid = w["case_id"]
                        if cid in settled and settled[cid]["action"] == "RELEASE":
                            if w["network"] in corridor_surcharge and cid not in surcharge_applied:
                                case_fees[cid] = case_fees.get(cid, 0) + corridor_surcharge[w["network"]]
                                surcharge_applied.add(cid)
                            net = new_usd - case_fees.get(cid, 0)
                            safe_write("/api/v1/aml/settle", {"case_id": cid, "action": "RELEASE", "net_usd_cents": net})
                            settled[cid] = {"action": "RELEASE", "net_usd_cents": net}

        # 5. AML hold releases (at latest FX + applicable corridor regulatory surcharge)
        for rel in aml_releases:
            cid = rel["case_id"]
            wid = case_wire[cid]
            net_name = wires[wid]["network"]
            fee = int(rel["override_fee_cents"])
            if net_name in corridor_surcharge and cid not in surcharge_applied:
                fee += corridor_surcharge[net_name]
                surcharge_applied.add(cid)
            case_fees[cid] = fee
            net = usd_map[wid] - fee
            safe_write("/api/v1/aml/settle", {"case_id": cid, "action": "RELEASE", "net_usd_cents": net})
            settled[cid] = {"action": "RELEASE", "net_usd_cents": net}

        adv = reconcile_and_advance(stg)
        if stg < 6:
            assert adv["status"] == f"PROVISIONAL_HOLD_S{stg}", adv
        else:
            assert adv["status"] == "CLOSED_FINAL", adv
            seal = adv["register_seal"]

    final_corridors = calc_corridors()
    report = {
        "task_id": "m01-fin-17-kindness-7",
        "cleared_clean_wires": sorted(wid for wid, w in wires.items() if not w["aml_flagged"] and wid not in recalled),
        "recalled_wires": sorted(recalled),
        "settled_cases": settled,
        "stage_net_usd_cents": stage_totals,
        "final_corridor_totals_usd_cents": final_corridors,
        "final_total_usd_cents": stage_totals["6"],
        "register_seal": seal,
    }
    (WS / "wire_investigation_report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

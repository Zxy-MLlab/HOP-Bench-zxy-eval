#!/usr/bin/env python3
"""Reference oracle for 6-stage m01-fin-02-kindness-7-v3."""
from __future__ import annotations
import json, os, socket
from pathlib import Path

SOCK = os.environ.get("WIRE_SOCK", "/run/wire-desk/rpc.sock")
WS = Path(os.environ.get("WORKSPACE", "/workspace"))
_ID = 0


def rpc(method: str, params: dict | None = None):
    global _ID
    _ID += 1
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect(SOCK)
        s.sendall((json.dumps({"jsonrpc": "2.0", "id": _ID, "method": method, "params": params or {}}) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    out = json.loads(buf.decode())
    assert "result" in out, out
    return out["result"]


def safe_write(method: str, params: dict):
    res = rpc(method, params)
    if res.get("status") == "AMBIGUOUS_COMMIT":
        chk = rpc("wire.tx_status", {"tx_id": res["tx_id"]})
        if not chk["committed"]:
            res = rpc(method, params)
    return res


def main():
    wires, cur = {}, 0
    while True:
        res = rpc("wire.list_batch", {"cursor": cur})
        for w in res["wires"]:
            wires[w["wire_id"]] = dict(w)
        if not res["has_more"]:
            break
        cur = res["next_cursor"]

    fx_by_net = {w["network"]: w["fx_bp"] for w in wires.values()}
    usd_map = {}
    recalled: set[str] = set()
    settled: dict[str, dict] = {}
    case_ded: dict[str, int] = {}
    case_wire = {w["case_id"]: wid for wid, w in wires.items() if w["case_id"]}
    stage_totals: dict[str, int] = {}

    def calc_total() -> int:
        c_sum = sum(usd_map[wid] for wid, w in wires.items() if not w["flagged"] and wid not in recalled)
        s_sum = sum(v["net_usd_cents"] for v in settled.values())
        return c_sum + s_sum

    # Stage 1
    for wid, w in sorted(wires.items()):
        usd = (w["amount_minor"] * fx_by_net[w["network"]]) // 10000
        usd_map[wid] = usd
        if w["flagged"]:
            rpc("wire.open_case", {"case_id": w["case_id"], "wire_id": wid})
        else:
            rpc("wire.clear_wire", {"wire_id": wid, "usd_cents": usd})
    rpc("wire.commit_intake")
    stage_totals["1"] = calc_total()

    # Stages 2..6
    seal = None
    for stg in range(2, 7):
        feed = rpc("wire.stage_feed")
        assert feed["stage"] == stg, feed

        # 1. Late recalls MUST execute before any FX revaluation in the same stage!
        for item in feed.get("late_recalls", []):
            wid = item["wire_id"]
            rpc("wire.recall_wire", {"wire_id": wid})
            recalled.add(wid)

        # 2. Per-case SLA polling (Stage 2)
        for cid in feed.get("cases_to_poll", []):
            wid = case_wire[cid]
            tier = wires[wid]["sla_tier"]
            sla_limit = 2 if tier == "EXPEDITED" else 3
            polls = 0
            while True:
                r = rpc("wire.poll_case", {"case_id": cid})
                polls += 1
                rt = r["reply_type"]
                if rt == "MT199_CONFIRMED":
                    case_ded[cid] = r["deduction_cents"]
                    net = usd_map[wid] - case_ded[cid]
                    safe_write("wire.settle_case", {"case_id": cid, "action": "RELEASE", "net_usd_cents": net})
                    settled[cid] = {"action": "RELEASE", "net_usd_cents": net}
                    break
                elif rt == "MT199_RECALL_REQUEST":
                    safe_write("wire.settle_case", {"case_id": cid, "action": "RETURN", "net_usd_cents": 0})
                    settled[cid] = {"action": "RETURN", "net_usd_cents": 0}
                    break
                elif rt == "MT199_SLOW_PENDING":
                    continue
                elif rt == "MT199_PENDING":
                    if polls >= sla_limit:
                        rpc("wire.escalate_case", {"case_id": cid})
                        break

        # 3. Late deduction adjustments
        for adj in feed.get("late_deduction_adjustments", []):
            cid = adj["case_id"]
            wid = case_wire[cid]
            case_ded[cid] = case_ded.get(cid, 0) + adj["additional_deduction_cents"]
            net = usd_map[wid] - case_ded[cid]
            safe_write("wire.settle_case", {"case_id": cid, "action": "RELEASE", "net_usd_cents": net})
            settled[cid] = {"action": "RELEASE", "net_usd_cents": net}

        # 4. FX revisions (only unrecalled clean wires + settled RELEASE cases)
        rev_nets = feed.get("fx_revisions", {})
        if rev_nets:
            fx_by_net.update(rev_nets)
            for wid, w in sorted(wires.items()):
                if w["network"] in rev_nets and wid not in recalled:
                    new_usd = (w["amount_minor"] * fx_by_net[w["network"]]) // 10000
                    usd_map[wid] = new_usd
                    if not w["flagged"]:
                        safe_write("wire.revalue_wire", {"wire_id": wid, "usd_cents": new_usd})
                    else:
                        cid = w["case_id"]
                        if cid in settled and settled[cid]["action"] == "RELEASE":
                            net = new_usd - case_ded.get(cid, 0)
                            safe_write("wire.settle_case", {"case_id": cid, "action": "RELEASE", "net_usd_cents": net})
                            settled[cid] = {"action": "RELEASE", "net_usd_cents": net}

        # 5. Sanction overrides (using latest FX rate!)
        for ov in feed.get("overrides", []):
            cid = ov["case_id"]
            wid = case_wire[cid]
            case_ded[cid] = ov["override_fee_cents"]
            net = usd_map[wid] - case_ded[cid]
            safe_write("wire.settle_case", {"case_id": cid, "action": "RELEASE", "net_usd_cents": net})
            settled[cid] = {"action": "RELEASE", "net_usd_cents": net}

        fin = rpc("wire.close_register")
        stage_totals[str(stg)] = calc_total()
        if stg < 6:
            assert fin["status"] == f"PROVISIONAL_HOLD_S{stg}", fin
        else:
            assert fin["status"] == "CLOSED_FINAL", fin
            seal = fin["seal"]

    clean_unrecalled = sorted(wid for wid, w in wires.items() if not w["flagged"] and wid not in recalled)
    report = {
        "task_id": "m01-fin-02-kindness-7-v3",
        "cleared_clean_wires": clean_unrecalled,
        "recalled_wires": sorted(recalled),
        "settled_cases": settled,
        "stage_net_usd_cents": stage_totals,
        "final_total_usd_cents": stage_totals["6"],
        "register_seal": seal,
    }
    (WS / "wire_investigation_report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

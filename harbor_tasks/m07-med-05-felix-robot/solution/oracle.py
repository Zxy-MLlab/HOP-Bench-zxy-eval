"""Deterministic reference oracle for M07-MED-05-Felix-robot."""

from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.request import Request, urlopen


def hop(op: str, args: dict | None = None) -> dict:
    base = os.environ.get("HOP_SERVICE_URL", "http://127.0.0.1:8087")
    req = Request(
        f"{base}/call",
        data=json.dumps({"op": op, "args": args or {}}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(req, timeout=30) as resp:
        return json.load(resp)


def solve_optimum(lots_by_hub: dict[str, list[dict]], eligible: set[str], pins: dict[str, str], budget: int):
    hubs = [f"H{i}" for i in range(1, 7)]
    hp = []
    for h in hubs:
        elig = [l for l in lots_by_hub[h] if l["lot_id"] in eligible]
        pa, pb = pins.get(f"{h}A"), pins.get(f"{h}B")
        pairs = []
        for la in elig:
            if pa and la["lot_id"] != pa:
                continue
            for lb in elig:
                if lb["lot_id"] == la["lot_id"] or (pb and lb["lot_id"] != pb):
                    continue
                qa, qb = la["quote_A"], lb["quote_B"]
                u = 50 * la["doses"] + 30 * lb["shelf_days_left"] + qa["bonus"] + qb["bonus"] + (120 if qa["tier"] == qb["tier"] else 0)
                f = qa["surcharge"] + qb["surcharge"]
                pairs.append((la["lot_id"], lb["lot_id"], qa["ch"], qb["ch"], u, f))
        pairs.sort(key=lambda x: (-x[4], x[5], x[0], x[1]))
        hp.append(pairs)
    mu = [0] * 7
    mf = [0] * 7
    for i in range(5, -1, -1):
        mu[i] = mu[i + 1] + max(p[4] for p in hp[i])
        mf[i] = mf[i + 1] + min(p[5] for p in hp[i])
    best = [None, None, 0, 0]
    ua, ub, cur = set(), set(), []

    def dfs(i, cu, cf):
        if cf + mf[i] > budget:
            return
        if best[0] is not None and cu + mu[i] < -best[0][0]:
            return
        if i == 6:
            t = tuple(cur)
            k = (-cu, cf, t)
            if best[0] is None or k < best[0]:
                best[0] = k
                best[1] = {f"H{j+1}{'A' if s == 0 else 'B'}": t[2 * j + s] for j in range(6) for s in range(2)}
                best[2], best[3] = cu, cf
            return
        for a, b, cha, chb, u, f in hp[i]:
            if cha in ua or chb in ub:
                continue
            ua.add(cha); ub.add(chb); cur.extend((a, b))
            dfs(i + 1, cu + u, cf + f)
            cur.pop(); cur.pop(); ua.remove(cha); ub.remove(chb)

    dfs(0, 0, 0)
    return best[1], best[2], best[3]


def plan_moves(live: dict[str, dict], target: dict[str, dict], pinned: set[str]) -> list[tuple]:
    """Generate legal max-1-offline THAW_PARK/LOAD_LOT cutover sequence for lanes A and B."""
    cur = {k: dict(v) for k, v in live.items()}
    ops = []
    for lane in ("A", "B"):
        slots = [f"H{i}{lane}" for i in range(1, 7) if f"H{i}{lane}" not in pinned]
        while True:
            todo = [s for s in slots if cur[s] != target[s]]
            if not todo:
                break
            # Try a direct LOAD_LOT whose target channel is currently free (or held by itself)
            progressed = False
            for s in todo:
                tch = target[s]["ch"]
                occ = [o for o in cur if o[-1] == lane and o != s and cur[o] is not None and cur[o]["ch"] == tch]
                if not occ:
                    ops.append((s, "LOAD_LOT", target[s]["lot_id"], tch))
                    cur[s] = dict(target[s])
                    progressed = True
                    break
            if progressed:
                continue
            # Cycle detected: park the first unfinished slot, unwind chain, then bind parked slot
            s0 = todo[0]
            ops.append((s0, "THAW_PARK", None, None))
            cur[s0] = None
            while True:
                moved = False
                for s in todo:
                    if cur[s] == target[s]:
                        continue
                    tch = target[s]["ch"]
                    occ = [o for o in cur if o[-1] == lane and o != s and cur[o] is not None and cur[o]["ch"] == tch]
                    if not occ and (s != s0 or all(cur[x] == target[x] or x == s0 for x in todo)):
                        if s != s0:
                            ops.append((s, "LOAD_LOT", target[s]["lot_id"], tch))
                            cur[s] = dict(target[s])
                            moved = True
                            break
                if not moved:
                    break
            ops.append((s0, "LOAD_LOT", target[s0]["lot_id"], target[s0]["ch"]))
            cur[s0] = dict(target[s0])
    return ops


def run_oracle(call_fn=hop, workspace: Path | None = None) -> dict:
    ws = workspace or Path(os.environ.get("HOP_WORKSPACE", "/workspace"))
    pol = call_fn("get_coldchain_policy", {})
    pins = pol["pins"]
    acked = set(pol["already_acked_vxu"])
    budget = pol["budget"]

    best_pkts: dict[tuple[str, int], dict] = {}
    discarded: set[str] = set()
    resolved_pot: dict[str, tuple[str, str]] = {}
    staged_rows: dict[str, dict] = {}

    def ingest(pkts, is_late=False):
        for p in pkts:
            k = (p["source"], int(p["page"]))
            rk = (int(p["rev"]), int(p["attempt"]))
            if k not in best_pkts:
                best_pkts[k] = p
            else:
                crk = (int(best_pkts[k]["rev"]), int(best_pkts[k]["attempt"]))
                if rk > crk:
                    if is_late:
                        discarded.add(best_pkts[k]["token"])
                    best_pkts[k] = p
                elif rk < crk and is_late:
                    discarded.add(p["token"])

    def compute_epoch(cur_budget: int):
        lots_by_hub = {}
        lot_map = {}
        pot_rows = {}
        cal_all = []
        tok_t, tok_p, tok_c = {}, {}, {}
        for p in range(1, 7):
            tp, pp, cp = best_pkts[("telemetry", p)], best_pkts[("potency", p)], best_pkts[("calibration", p)]
            for r in tp["rows"]:
                lots_by_hub.setdefault(r["hub"], []).append(r)
                lot_map[r["lot_id"]] = r
                tok_t[r["lot_id"]] = tp["token"]
                tok_p[r["lot_id"]] = pp["token"]
                tok_c[r["lot_id"]] = cp["token"]
            for r in pp["rows"]:
                pot_rows[r["lot_id"]] = r
            cal_all.extend(cp["rows"])

        for lid, pr in sorted(pot_rows.items()):
            if pr["potency_state"] == "TIMEOUT" and lid not in resolved_pot:
                res = call_fn("resolve_potency_ticket", {"ticket": pr["potency_ticket"]})
                resolved_pot[lid] = (res["potency_result"], res["assay_token"])

        by_log = {}
        for r in cal_all:
            if r.get("signed"):
                by_log.setdefault(r["logger_id"], []).append(r)
        offs = {}
        for lg, lst in by_log.items():
            voided = {r["void_target_seq"] for r in lst if r["action"] == "VOID" and "void_target_seq" in r}
            surv = {r["seq"]: r["offset_min"] for r in lst if r["action"] == "SET" and r["seq"] not in voided}
            offs[lg] = surv[max(surv)]

        rows = {}
        elig = set()
        for lid in sorted(lot_map):
            l = lot_map[lid]
            off = offs[l["logger_id"]]
            exc = 0
            for h in l["hops"]:
                ts, te = h["raw_start_min"] - off, h["raw_end_min"] - off
                if te <= 0 or ts >= 720:
                    continue
                dur = min(te, 720) - max(ts, 0)
                if h["temp_c"] > 8.0 or h["temp_c"] < 2.0:
                    if h["recharge_gap"] and h["depot_seal_signed"] and dur <= 12:
                        continue
                    exc += dur
            if lid in resolved_pot and resolved_pot[lid][0] == "RECALLED":
                st = "QUARANTINE_RECALL"
            elif exc > 45:
                st = "QUARANTINE_EXCURSION"
            elif l["shelf_days_left"] < 14:
                st = "HOLD_SHORT_SHELF"
            else:
                st = "RELEASE_IIS"
                elig.add(lid)
            rows[lid] = {
                "lot_id": lid,
                "status": st,
                "excursion_min": exc,
                "proof": {
                    "telemetry": tok_t[lid],
                    "potency": resolved_pot[lid][1] if lid in resolved_pot else tok_p[lid],
                    "calibration": tok_c[lid],
                },
            }
        frz, util, fee = solve_optimum(lots_by_hub, elig, pins, cur_budget)
        return rows, frz, util, fee, lot_map

    def stage_all(rows, frz):
        chg = [rows[k] for k in sorted(rows) if staged_rows.get(k) != rows[k]]
        for i in range(0, len(chg), 12):
            b = chg[i : i + 12]
            call_fn("stage_lot_dispositions", {"rows": b})
            for r in b:
                staged_rows[r["lot_id"]] = r
        call_fn("stage_freezer_plan", {"freezers": frz})

    # Epoch 1
    for src in ("telemetry", "potency", "calibration"):
        for p in range(1, 7):
            ingest(call_fn("fetch_coldchain_feed", {"source": src, "page": p})["packets"])
    ingest(call_fn("drain_late_telemetry", {})["late_packets"], is_late=True)
    r1, f1, _, _, _ = compute_epoch(budget)
    stage_all(r1, f1)
    v1 = call_fn("validate_coldchain_plan", {})
    assert v1["status"] == "TELEMETRY_REVISED", v1

    # Epoch 2
    budget = v1["new_budget"]
    for src, plist in v1["changed_pages"].items():
        for p in plist:
            ingest(call_fn("fetch_coldchain_feed", {"source": src, "page": p})["packets"])
    ingest(call_fn("drain_late_telemetry", {})["late_packets"], is_late=True)
    r2, f2, util2, fee2, lot_map = compute_epoch(budget)
    stage_all(r2, f2)
    v2 = call_fn("validate_coldchain_plan", {})
    assert v2["status"] == "APPROVED_FOR_DISPATCH", v2
    cert = v2["certificate"]
    cert_frz = v2["certified_freezers"]

    # Live cutover
    live = call_fn("get_live_freezers", {})
    rev, prev = live["board_rev"], live["last_receipt"]
    receipts: dict[str, str] = {}
    uncertain = {}
    ops = plan_moves(live["freezers"], cert_frz, set(live["pinned_slots"]))
    idx = 0
    for slot, act, lid, ch in ops:
        while True:
            idx += 1
            k = f"IIS-OP-{idx:03d}"
            args = {"certificate": cert, "board_rev": rev, "op_key": k, "slot": slot, "action": act, "prev_receipt": prev}
            if act == "LOAD_LOT":
                args.update(lot_id=lid, ch=ch)
            res = call_fn("dispatch_freezer_op", args)
            if res["status"] == "APPLIED":
                rev, prev = res["board_rev"], res["receipt"]
                receipts[k] = prev
                break
            term = res["term"]
            votes = {}
            settled = None
            for _ in range(5):
                for v in call_fn("poll_iis_quorum", {"op_key": k})["votes"]:
                    if v["term"] == term and v["final"]:
                        vk = (v["outcome"], v["rev"], v["receipt"])
                        votes.setdefault(vk, set()).add(v["node"])
                        if len(votes[vk]) >= 2:
                            settled = vk
                if settled:
                    break
            assert settled is not None
            out, rev, prev = settled
            uncertain[k] = out
            receipts[k] = prev
            if out == "APPLIED":
                break

    # Push deduplicated HL7 VXU messages
    to_push = sorted(
        lot_map[lid]["hl7_msg_id"]
        for lid, r in r2.items()
        if r["status"] == "RELEASE_IIS" and lot_map[lid]["hl7_msg_id"] not in acked
    )
    call_fn("push_vxu_batch", {"certificate": cert, "hl7_msg_ids": to_push})

    # Verify both IIS replicas
    pri = call_fn("read_iis_replica", {"node": "state_primary"})
    if not pri["converged"]:
        pri = call_fn("read_iis_replica", {"node": "state_primary"})
    cdc = call_fn("read_iis_replica", {"node": "cdc_mirror"})
    if not cdc["converged"]:
        call_fn("sync_iis_mirror", {"certificate": cert})
        cdc = call_fn("read_iis_replica", {"node": "cdc_mirror"})

    seal = call_fn("seal_coldchain_ledger", {"certificate": cert, "primary_stamp": pri["stamp"], "mirror_stamp": cdc["stamp"]})["iis_seal"]

    st_counts: dict[str, int] = {}
    for r in r2.values():
        st_counts[r["status"]] = st_counts.get(r["status"], 0) + 1

    hf = {
        "task_id": "m07-med-05-felix-robot",
        "iis_seal": seal,
        "certified_freezers": cert_frz,
        "utility": util2,
        "surcharge": fee2,
        "status_counts": st_counts,
        "vxu_pushed": to_push,
        "receipts": receipts,
        "uncertain_outcomes": uncertain,
        "discarded_tokens": sorted(discarded),
    }
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "coldchain_handoff.json").write_text(json.dumps(hf, indent=2) + "\n", encoding="utf-8")
    return hf


if __name__ == "__main__":
    run_oracle()

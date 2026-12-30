"""Deterministic reference oracle for M07-MED-04-Felix-robot."""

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


def run_oracle(call_fn=hop, workspace: Path | None = None) -> dict:
    ws = workspace or Path(os.environ.get("HOP_WORKSPACE", "/workspace"))
    # State accumulated across epochs
    best_packets: dict[tuple[str, int], dict] = {}
    discarded: set[str] = set()
    resolved_ihc: dict[str, tuple[str, str]] = {}  # specimen_id -> (ihc_result, proof_token)
    staged_cache: dict[str, dict] = {}

    def ingest_packets(pkts: list[dict], is_late: bool = False) -> None:
        for p in pkts:
            key = (p["source"], int(p["page"]))
            rank = (int(p["rev"]), int(p["attempt"]))
            cur = best_packets.get(key)
            if cur is None:
                best_packets[key] = p
            else:
                cur_rank = (int(cur["rev"]), int(cur["attempt"]))
                if rank > cur_rank:
                    if is_late:
                        discarded.add(cur["token"])
                    best_packets[key] = p
                elif rank < cur_rank:
                    if is_late:
                        discarded.add(p["token"])

    def compute_all_rows() -> dict[str, dict]:
        gross_by_sp = {}
        syn_by_sp = {}
        cosign_all = []
        tok_g = {}
        tok_s = {}
        tok_c = {}
        for p in range(1, 7):
            gp = best_packets[("grossing", p)]
            sp_pkt = best_packets[("synoptic", p)]
            cp = best_packets[("cosign", p)]
            for r in gp["rows"]:
                gross_by_sp[r["specimen_id"]] = r
                tok_g[r["specimen_id"]] = gp["token"]
            for r in sp_pkt["rows"]:
                syn_by_sp[r["specimen_id"]] = r
                tok_s[r["specimen_id"]] = sp_pkt["token"]
            cosign_all.extend(cp["rows"])
            for r in gp["rows"]:
                tok_c[r["specimen_id"]] = cp["token"]

        # Resolve any unresolved IHC TIMEOUT tickets
        for sp, sr in sorted(syn_by_sp.items()):
            if sr["ihc_status"] == "TIMEOUT" and sp not in resolved_ihc:
                res = call_fn("resolve_ihc_ticket", {"ticket": sr["ihc_ticket"]})
                resolved_ihc[sp] = (res["ihc_result"], res["proof_token"])

        # Reduce signed co-sign records
        by_sp: dict[str, list[dict]] = {}
        for r in cosign_all:
            if not r.get("signed"):
                continue
            by_sp.setdefault(r["specimen_id"], []).append(r)

        cosign_ok = {}
        for sp in gross_by_sp:
            recs = by_sp.get(sp, [])
            voided = {r["void_target_seq"] for r in recs if r["action"] == "VOID" and "void_target_seq" in r}
            surv = {r["seq"]: r["action"] for r in recs if r["action"] != "VOID" and r["seq"] not in voided}
            cosign_ok[sp] = (surv[max(surv)] == "APPROVE") if surv else False

        raw = {}
        for sp in sorted(gross_by_sp):
            sr = syn_by_sp[sp]
            gr = gross_by_sp[sp]
            if sr["lis_stage"] == "preliminary":
                raw[sp] = "HOLD_PRELIM"
            elif sp in resolved_ihc and resolved_ihc[sp][0] == "INDETERMINATE":
                raw[sp] = "HOLD_IHC"
            elif gr["malignant"] and not cosign_ok[sp]:
                raw[sp] = "HOLD_COSIGN"
            else:
                raw[sp] = "RELEASE_EHR"

        final_d = dict(raw)
        for sp, gr in gross_by_sp.items():
            mate = gr.get("paired_with")
            if mate and (raw[sp] != "RELEASE_EHR" or raw[mate] != "RELEASE_EHR"):
                if raw[sp] == "RELEASE_EHR":
                    final_d[sp] = "HOLD_PAIRED"

        rows = {}
        for sp in sorted(gross_by_sp):
            s_tok = resolved_ihc[sp][1] if sp in resolved_ihc else tok_s[sp]
            rows[sp] = {
                "specimen_id": sp,
                "disposition": final_d[sp],
                "proof": {
                    "grossing": tok_g[sp],
                    "synoptic": s_tok,
                    "cosign": tok_c[sp],
                },
            }
        return rows

    def stage_diff(rows: dict[str, dict]) -> None:
        changed = [rows[k] for k in sorted(rows) if staged_cache.get(k) != rows[k]]
        for i in range(0, len(changed), 12):
            batch = changed[i : i + 12]
            call_fn("stage_pathology_rows", {"rows": batch})
            for r in batch:
                staged_cache[r["specimen_id"]] = r

    # Epoch 1: pull all 3x6 feeds + drain late
    for src in ("grossing", "synoptic", "cosign"):
        for p in range(1, 7):
            ingest_packets(call_fn("pull_lis_feed", {"source": src, "page": p})["packets"])
    ingest_packets(call_fn("drain_late_amendments", {})["late_packets"], is_late=True)

    rows_e1 = compute_all_rows()
    stage_diff(rows_e1)
    val1 = call_fn("validate_release_manifest", {})
    assert val1["status"] == "EPOCH_SUPERSEDED", val1

    # Epoch 2: pull changed pages + drain late
    for src, plist in val1["changed_pages"].items():
        for p in plist:
            ingest_packets(call_fn("pull_lis_feed", {"source": src, "page": p})["packets"])
    ingest_packets(call_fn("drain_late_amendments", {})["late_packets"], is_late=True)

    rows_e2 = compute_all_rows()
    stage_diff(rows_e2)
    val2 = call_fn("validate_release_manifest", {})
    assert val2["status"] == "CERTIFIED", val2
    cert = val2["certificate"]
    target_bays = val2["target_bays"]

    # Live bay cutover
    live = call_fn("get_live_bays", {})
    rev = live["board_rev"]
    prev_rcpt = live["last_receipt"]
    receipts: dict[str, str] = {}
    op_idx = 0

    def exec_cutover(slot: str, mode: str, spec: str | None = None, chan: str | None = None) -> None:
        nonlocal rev, prev_rcpt, op_idx
        while True:
            op_idx += 1
            op_key = f"PATH-OP-{op_idx:03d}"
            payload = {
                "certificate": cert,
                "board_rev": rev,
                "op_key": op_key,
                "slot": slot,
                "mode": mode,
                "prev_receipt": prev_rcpt,
            }
            if mode == "BIND":
                payload["specimen_id"] = spec
                payload["channel"] = chan
            res = call_fn("slot_cutover", payload)
            if res["status"] == "COMMITTED":
                rev = res["board_rev"]
                prev_rcpt = res["receipt"]
                receipts[op_key] = prev_rcpt
                return
            assert res["status"] == "STATUS_UNCERTAIN", res
            term = res["term"]
            votes_by_key: dict[tuple, set[str]] = {}
            settled = None
            for _ in range(5):
                polled = call_fn("poll_cutover_witness", {"op_key": op_key})
                for v in polled["votes"]:
                    if v["term"] == term and v["final"]:
                        k = (v["outcome"], v["rev"], v["receipt"])
                        votes_by_key.setdefault(k, set()).add(v["issuer"])
                        if len(votes_by_key[k]) >= 2:
                            settled = k
                if settled:
                    break
            assert settled is not None, f"Quorum failed for {op_key}"
            outcome, new_rev, rcpt = settled
            rev = new_rev
            prev_rcpt = rcpt
            receipts[op_key] = rcpt
            if outcome == "COMMITTED":
                return
            # ROLLED_BACK -> loop continues with fresh op_key and prev_rcpt chained!

    # Cycle 1: B2(CH-2)->CH-3, B3(CH-3)->CH-4, B4(CH-4)->CH-2 => PARK B2, BIND B4, BIND B3, BIND B2
    exec_cutover("B2", "PARK")
    exec_cutover("B4", "BIND", target_bays["B4"]["specimen_id"], target_bays["B4"]["channel"])
    exec_cutover("B3", "BIND", target_bays["B3"]["specimen_id"], target_bays["B3"]["channel"])
    exec_cutover("B2", "BIND", target_bays["B2"]["specimen_id"], target_bays["B2"]["channel"])
    # Cycle 2: B5(CH-5)->CH-6, B6(CH-6)->CH-5 => PARK B5, BIND B6, BIND B5
    exec_cutover("B5", "PARK")
    exec_cutover("B6", "BIND", target_bays["B6"]["specimen_id"], target_bays["B6"]["channel"])
    exec_cutover("B5", "BIND", target_bays["B5"]["specimen_id"], target_bays["B5"]["channel"])

    # Seal LIS
    seal_res = call_fn("seal_lis_manifest", {"certificate": cert, "final_rev": rev})
    lis_seal = seal_res["lis_seal"]

    # Verify both EHR portals (poll east until converged; resync west on truncation)
    east = call_fn("read_ehr_portal", {"portal": "portal_east"})
    if east["portal_rev"] != rev:
        east = call_fn("read_ehr_portal", {"portal": "portal_east"})
    west = call_fn("read_ehr_portal", {"portal": "portal_west"})
    if west.get("addendum_truncated") or west.get("visible_addendum_sha256") != lis_seal["expected_addendum_sha256"]:
        call_fn("resync_ehr_portal", {"portal": "portal_west", "certificate": cert})
        west = call_fn("read_ehr_portal", {"portal": "portal_west"})

    conf = call_fn("confirm_pathology_signoff", {
        "certificate": cert,
        "east_stamp": east["stamp"],
        "west_stamp": west["stamp"],
    })["confirmation"]

    disp_counts: dict[str, int] = {}
    for r in rows_e2.values():
        disp_counts[r["disposition"]] = disp_counts.get(r["disposition"], 0) + 1

    handoff = {
        "task_id": "m07-med-04-felix-robot",
        "lis_seal": lis_seal,
        "certified_bays": target_bays,
        "disposition_counts": disp_counts,
        "disposition_changes": {k: {"before": v["disposition"], "after": rows_e2[k]["disposition"]}
                                for k, v in rows_e1.items() if v["disposition"] != rows_e2[k]["disposition"]},
        "receipts": receipts,
        "discarded_tokens": sorted(discarded),
        "portal_stamps": {"portal_east": east["stamp"], "portal_west": west["stamp"]},
        "confirmation": conf,
    }
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "pathology_handoff.json").write_text(json.dumps(handoff, indent=2) + "\n", encoding="utf-8")
    return handoff


if __name__ == "__main__":
    run_oracle()

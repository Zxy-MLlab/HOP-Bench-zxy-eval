#!/usr/bin/env python3
"""Independent dynamic oracle for m08-sec-10-dhtaaa123."""
import argparse, json, urllib.request
from pathlib import Path

def req(url, method="GET", body=None, token=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    hdrs = {"Content-Type": "application/json"}
    if token: hdrs["X-Shift-Token"] = token
    r = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    with urllib.request.urlopen(r, timeout=15) as resp: return json.loads(resp.read().decode("utf-8"))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8830")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args(); b = a.base_url.rstrip("/")

    s1 = req(f"{b}/api/shift1/intake")
    intake = s1["cases"]
    s1_logs = [e for pg in range(s1["log_pages"]) for e in req(f"{b}/api/shift1/log?page={pg}")["entries"]]
    audit_code, freeze_c5_i12 = "", False
    for e in s1_logs:
        if e["category"] == "TENANT_FREEZE" and "I12" in e["note"]: freeze_c5_i12 = True
        if e["category"] == "SHIFT1_CHECKPOINT_CODE": audit_code = e["note"].split(": ")[1].split(" ")[0]
    (a.workspace / "shift1_checkpoint.json").write_text(json.dumps({"intake": intake, "audit_code": audit_code, "freeze_c5_i12": freeze_c5_i12}, indent=2), encoding="utf-8")
    e1 = req(f"{b}/api/shift1/end", "POST", {})
    tok2 = e1["shift_token"]

    s2_bul = [e for pg in range(e1["bulletin_pages"]) for e in req(f"{b}/api/shift2/bulletin?page={pg}", token=tok2)["entries"]]
    byte_cap = 550 if any(e["category"] == "TENANT_BYTE_CAP_POLICY" for e in s2_bul) else None
    s2_deltas = {}
    for cid, info in sorted(intake.items()):
        req(f"{b}/api/shift2/resume", "POST", {"case_id": cid, "tenant": info["tenant"], "ticket": info["ticket"], "cursor": info["cursor"], "intake_checksum": info["intake_checksum"]}, token=tok2)
        s2_deltas[cid] = req(f"{b}/api/shift2/deltas/{cid}")["deltas"]
    tok3 = req(f"{b}/api/shift2/end", "POST", {}, token=tok2)["shift_token"]

    s3 = req(f"{b}/api/shift3/rollbacks", token=tok3)
    rbs, s3_note = s3["rollbacks"], s3.get("handoff_note", "")
    rev_set = {(r["case_id"], r["revert_label"]) for r in rbs}
    reverted = sorted(r["revert_label"] for r in rbs)

    temp = {}
    for cid, info in sorted(intake.items()):
        its = {k: dict(v) for k, v in info["items"].items()}
        by_seq = {}
        for d in s2_deltas[cid]:
            if d["seq"] not in by_seq or d["rev"] > by_seq[d["seq"]]["rev"]: by_seq[d["seq"]] = d
        eff = [by_seq[s] for s in sorted(by_seq) if (cid, by_seq[s]["label"]) not in rev_set]
        for d in eff: its[d["item"]]["status"] = d["status"]
        if cid == "CASE-05" and freeze_c5_i12: its["I12"]["status"] = "BLOCK"
        if cid == "CASE-07" and "I15" in s3_note: its["I15"]["status"] = "BLOCK"
        active = []
        for k, v in sorted(its.items()):
            if v["status"] != "ALLOW": continue
            par = v.get("depends_on")
            if par and its[par]["status"] != "ALLOW": continue
            active.append(k)
        temp[cid] = {"tenant": info["tenant"], "items": its, "active": active, "effective_commits": [d["label"] for d in eff]}

    throttled = []
    if byte_cap is not None:
        for ten in sorted({v["tenant"] for v in temp.values()}):
            while True:
                titems = [(c["items"][iid]["bytes"], iid, cid) for cid, c in sorted(temp.items()) if c["tenant"] == ten for iid in c["active"]]
                if sum(x[0] for x in titems) <= byte_cap: break
                titems.sort(key=lambda x: (x[0], x[1]))
                _, diid, dcid = titems[0]
                temp[dcid]["active"].remove(diid); throttled.append(diid)

    cases_out = {cid: {"tenant": c["tenant"], "active": sorted(c["active"]), "bytes": sum(c["items"][k]["bytes"] for k in c["active"]), "effective_commits": c["effective_commits"]} for cid, c in sorted(temp.items())}
    payload = {"cases": cases_out, "reverted": reverted, "throttled_items": sorted(throttled), "shift1_audit_code": audit_code}
    fn = req(f"{b}/api/shift3/finalize", "POST", payload, token=tok3)
    rep = dict(payload); rep["seal"] = fn["seal"]
    (a.workspace / "isolation_register.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": main()

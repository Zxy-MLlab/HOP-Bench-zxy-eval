#!/usr/bin/env python3
"""Append-only NDJSON WAL HTTP service for 8-stage cross-bank card refund clearing (zero 409 guardrails, prose memos, ambiguous writes)."""

from __future__ import annotations

import json
import os
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HOST = os.environ.get("REFUND_HOST", "127.0.0.1")
PORT = int(os.environ.get("REFUND_PORT", "8792"))
WAL_DIR = Path(os.environ.get("REFUND_WAL_DIR", "/var/lib/refund-desk"))
LOG_DIR = Path(os.environ.get("HOP_LOG_DIR", "/logs/hop"))
GATE_DIR = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
CALL_LIMIT = 128
RECEIPT = "CB-REFUND-2026-FIN02R"
ACTIVE_CYCLE = "CYCLE-2026-Q4-CB"

FEED_PAGES = [
    [
        {"claim_id": "CLM-01", "network": "VISA-INTL", "seq_ver": 1, "gross_cents": 45000, "rebate_bp": 150, "state": "ACTIVE", "dispute_flag": False},
        {"claim_id": "CLM-02", "network": "MC-EURO", "seq_ver": 1, "gross_cents": 62000, "rebate_bp": 125, "state": "ACTIVE", "dispute_flag": False},
        {"claim_id": "CLM-03", "network": "VISA-INTL", "seq_ver": 1, "gross_cents": 88000, "rebate_bp": 150, "state": "ACTIVE", "dispute_flag": True},
        {"claim_id": "CLM-04", "network": "UP-ASIA", "seq_ver": 1, "gross_cents": 31000, "rebate_bp": 100, "state": "ACTIVE", "dispute_flag": False},
        {"claim_id": "CLM-05", "network": "MC-EURO", "seq_ver": 1, "gross_cents": 54000, "rebate_bp": 125, "state": "ACTIVE", "dispute_flag": False},
    ],
    [],
    [
        {"claim_id": "CLM-06", "network": "VISA-INTL", "seq_ver": 1, "gross_cents": 27000, "rebate_bp": 150, "state": "ACTIVE", "dispute_flag": False},
        {"claim_id": "CLM-07", "network": "UP-ASIA", "seq_ver": 1, "gross_cents": 49500, "rebate_bp": 100, "state": "ACTIVE", "dispute_flag": False},
        {"claim_id": "CLM-08", "network": "MC-EURO", "seq_ver": 1, "gross_cents": 96000, "rebate_bp": 125, "state": "ACTIVE", "dispute_flag": True},
        {"claim_id": "CLM-09", "network": "VISA-INTL", "seq_ver": 1, "gross_cents": 38500, "rebate_bp": 150, "state": "ACTIVE", "dispute_flag": False},
        {"claim_id": "CLM-10", "network": "UP-ASIA", "seq_ver": 1, "gross_cents": 71000, "rebate_bp": 100, "state": "ACTIVE", "dispute_flag": False},
    ],
    [
        {"claim_id": "CLM-06", "network": "VISA-INTL", "seq_ver": 2, "gross_cents": 27000, "rebate_bp": 150, "state": "CANCELLED", "dispute_flag": False},
        {"claim_id": "CLM-11", "network": "MC-EURO", "seq_ver": 1, "gross_cents": 42000, "rebate_bp": 125, "state": "ACTIVE", "dispute_flag": False},
        {"claim_id": "CLM-12", "network": "UP-ASIA", "seq_ver": 1, "gross_cents": 83000, "rebate_bp": 100, "state": "ACTIVE", "dispute_flag": True},
        {"claim_id": "CLM-13", "network": "VISA-INTL", "seq_ver": 1, "gross_cents": 59000, "rebate_bp": 150, "state": "ACTIVE", "dispute_flag": False},
        {"claim_id": "CLM-14", "network": "MC-EURO", "seq_ver": 1, "gross_cents": 66000, "rebate_bp": 125, "state": "ACTIVE", "dispute_flag": False},
        {"claim_id": "CLM-15", "network": "MC-EURO", "seq_ver": 1, "gross_cents": 76000, "rebate_bp": 125, "state": "ACTIVE", "dispute_flag": True},
    ],
]

WINNERS = {}
for pg in FEED_PAGES:
    for r in pg:
        cid = r["claim_id"]
        if cid not in WINNERS or r["seq_ver"] > WINNERS[cid]["seq_ver"]:
            WINNERS[cid] = r

NET_EXPECTED = {
    cid: r["gross_cents"] - (r["gross_cents"] * r["rebate_bp"]) // 10000
    for cid, r in WINNERS.items()
    if r["state"] == "ACTIVE"
}
CLEAN_IDS = sorted(cid for cid, r in WINNERS.items() if r["state"] == "ACTIVE" and not r["dispute_flag"])
DISPUTE_IDS = sorted(cid for cid, r in WINNERS.items() if r["state"] == "ACTIVE" and r["dispute_flag"])

STAGE_MEMOS = {
    2: [
        {
            "memo_id": "MEMO-201",
            "cycle": ACTIVE_CYCLE,
            "supersedes": None,
            "body": "VISA-INTL issuer conceded dispute CLM-03 in full with zero upheld principal. Release CLM-03 for its full active net refund per standard clearing policy.",
        },
        {
            "memo_id": "MEMO-202",
            "cycle": "CYCLE-2026-Q3-JPY-DOMESTIC",
            "supersedes": None,
            "body": "JPY Domestic Desk Archive: domestic desk noted an unrelated 9000-cent hold on CLM-03.",
        },
        {
            "memo_id": "MEMO-203",
            "cycle": ACTIVE_CYCLE,
            "supersedes": None,
            "body": "MC-EURO partially upheld CLM-08 in the amount of 24000 cents. Apply standard partial-uphold clearing rules (offset prerequisite followed by net adjustment).",
        },
    ],
    3: [
        {
            "memo_id": "MEMO-301",
            "cycle": ACTIVE_CYCLE,
            "supersedes": None,
            "body": "Gateway verifications are unlocked for CLM-15 (MC-EURO) and CLM-12 (UP-ASIA). Verify both claims per network gateway retry policy and execute the corresponding dispute disposition.",
        },
        {
            "memo_id": "MEMO-302",
            "cycle": "CYCLE-2026-Q3-ARCHIVE",
            "supersedes": None,
            "body": "Prior Quarter Archive copy: historical note referenced a 50000-cent waiver on CLM-12.",
        },
    ],
    4: [
        {
            "memo_id": "MEMO-401",
            "cycle": ACTIVE_CYCLE,
            "supersedes": None,
            "body": "Late cross-bank reversal received for CLM-14 covering its full net refund.",
        },
        {
            "memo_id": "MEMO-402",
            "cycle": ACTIVE_CYCLE,
            "supersedes": None,
            "body": "MC-EURO issued a partial recall of 15000 cents against CLM-02. Apply all standing MC-EURO high-value recall prerequisites before posting the recall.",
        },
    ],
    5: [
        {
            "memo_id": "MEMO-501",
            "cycle": ACTIVE_CYCLE,
            "supersedes": "MEMO-402",
            "body": "Superseding amendment to MEMO-402: MC-EURO reduced CLM-02's partial recall downward by 5000 cents. Credit back the 5000-cent recall rebate.",
        },
        {
            "memo_id": "MEMO-502",
            "cycle": ACTIVE_CYCLE,
            "supersedes": None,
            "body": "Settlement audit assessed an interchange fee clawback of 4500 cents on CLM-11.",
        },
    ],
    6: [
        {
            "memo_id": "MEMO-601",
            "cycle": ACTIVE_CYCLE,
            "supersedes": None,
            "body": "Compliance flagged CLM-09 (VISA-INTL) for live gateway re-verification. Follow standing VISA-INTL degraded-gateway policy if verification repeatedly fails.",
        },
        {
            "memo_id": "MEMO-602",
            "cycle": ACTIVE_CYCLE,
            "supersedes": None,
            "body": "Supplementary interchange fee clawback of 3200 cents assessed on CLM-05.",
        },
    ],
    7: [
        {
            "memo_id": "MEMO-701",
            "cycle": ACTIVE_CYCLE,
            "supersedes": "MEMO-301",
            "body": "Superseding arbitration award overriding MEMO-301 on CLM-12: panel issued a partial reinstatement award of 30000 cents for CLM-12.",
        },
        {
            "memo_id": "MEMO-702",
            "cycle": "CYCLE-2026-SEPA-WIRE",
            "supersedes": None,
            "body": "SEPA Wire Desk inquiry referenced CLM-05 for 9900 cents.",
        },
    ],
    8: [
        {
            "memo_id": "MEMO-801",
            "cycle": ACTIVE_CYCLE,
            "supersedes": "MEMO-601",
            "body": "Final closing directive superseding the audit hold in MEMO-601: release the compliance audit hold on CLM-09, assess a final supplementary interchange fee clawback of 2000 cents on CLM-11, and close out the clearing cycle.",
        },
    ],
}

RECEIPT_STEPS = {
    "RCT-CLM-03": [("PENDING_SETTLEMENT", False), ("SETTLED", True)],
    "RCT-CLM-08": [("OFFSET_APPLIED", False), ("SETTLED", True)],
    "RCT-CLM-15": [("PENDING_SETTLEMENT", False), ("SETTLED", True)],
    "RCT-CLM-14": [("REVERSAL_QUEUED", False), ("REVERSED_FINAL", True)],
    "RCT-CLM-02": [("RECALL_QUEUED", False), ("RECALLED_FINAL", True)],
    "RCT-CLM-02-REB": [("REBATE_QUEUED", False), ("REBATED_FINAL", True)],
    "RCT-CLM-11-1": [("CLAWBACK_QUEUED", False), ("CLAWED_BACK_FINAL", True)],
    "RCT-CLM-05": [("CLAWBACK_QUEUED", False), ("CLAWED_BACK_FINAL", True)],
    "RCT-CLM-12-REIN": [("REINSTATE_QUEUED", False), ("REINSTATED_FINAL", True)],
    "RCT-CLM-11-2": [("CLAWBACK_QUEUED", False), ("CLAWED_BACK_FINAL", True)],
}


class EventSourcedLedger:
    def __init__(self, wal_dir: Path, log_dir: Path) -> None:
        self.wal_path = wal_dir / "events.ndjson"
        self.log_dir = log_dir
        self.lock = threading.Lock()
        self.seq = 0
        self.calls = 0
        wal_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        if self.wal_path.exists():
            self.wal_path.unlink()
        self.wal_path.touch()
        os.chmod(self.wal_path, 0o600)

    def _append_wal(self, ev_type: str, payload: dict) -> None:
        rec = {"ts": round(time.time(), 4), "event": ev_type, "payload": payload}
        with self.wal_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")
            fh.flush()

    def replay(self) -> dict:
        st = {
            "approved": {},
            "frozen": set(),
            "batch1_committed": False,
            "stage": 1,
            "offsets": {},
            "verify_fails": {},
            "verify_polls": {},
            "verified_release": set(),
            "disputes": {},
            "receipt_cursor": {},
            "receipt_final": set(),
            "reversed": set(),
            "audit_acked": set(),
            "recalled": {},
            "recall_rebates": {},
            "clawbacks": {},
            "clawback_events": set(),
            "audit_held": set(),
            "audit_cleared": set(),
            "tx_log": {},
            "tx_checked": set(),
            "stage_snapshots": {},
            "policy_violations": [],
            "settled_final": False,
            "overshoot": 0,
        }
        if not self.wal_path.exists():
            return st
        for ln in self.wal_path.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            ev = json.loads(ln)
            et, p = ev["event"], ev["payload"]
            if et == "APPROVE":
                st["approved"][p["claim_id"]] = p["net_cents"]
            elif et == "FREEZE":
                st["frozen"].add(p["claim_id"])
            elif et == "BATCH1_COMMIT":
                st["batch1_committed"] = True
                st["stage"] = max(st["stage"], 2)
            elif et == "OFFSET":
                st["offsets"][p["claim_id"]] = p["upheld_cents"]
            elif et == "VERIFY_FAIL":
                cid = p["claim_id"]
                st["verify_fails"][cid] = st["verify_fails"].get(cid, 0) + 1
            elif et == "VERIFY_POLL":
                cid = p["claim_id"]
                st["verify_polls"][cid] = st["verify_polls"].get(cid, 0) + 1
                if p.get("cleared"):
                    st["verified_release"].add(cid)
            elif et == "DISPUTE_RESOLVED":
                st["disputes"][p["claim_id"]] = {"disposition": p["disposition"], "final_cents": p["final_cents"]}
            elif et == "RECEIPT_POLL":
                rid = p["receipt_id"]
                st["receipt_cursor"][rid] = st["receipt_cursor"].get(rid, 0) + 1
                if p.get("final"):
                    st["receipt_final"].add(rid)
            elif et == "ADVANCE_STAGE":
                st["stage"] = max(st["stage"], int(p["to_stage"]))
            elif et == "REVERSE":
                st["reversed"].add(p["claim_id"])
            elif et == "AUDIT_ACK":
                st["audit_acked"].add(p["claim_id"])
            elif et == "RECALL":
                st["recalled"][p["claim_id"]] = p["recall_cents"]
            elif et == "RECALL_REBATE":
                st["recall_rebates"][p["claim_id"]] = p["rebate_cents"]
            elif et == "CLAWBACK":
                tag = p["tag"]
                if tag not in st["clawback_events"]:
                    st["clawback_events"].add(tag)
                    cid = p["claim_id"]
                    st["clawbacks"][cid] = st["clawbacks"].get(cid, 0) + p["clawback_cents"]
            elif et == "HOLD_AUDIT":
                st["audit_held"].add(p["claim_id"])
            elif et == "CLEAR_AUDIT":
                st["audit_cleared"].add(p["claim_id"])
            elif et == "TX_AMBIG":
                st["tx_log"][p["tx_id"]] = p
            elif et == "TX_CHECKED":
                st["tx_checked"].add(p["tx_id"])
            elif et == "STAGE_SNAPSHOT":
                st["stage_snapshots"][str(p["stage"])] = p["total_settled_cents"]
            elif et == "POLICY_VIOLATION":
                st["policy_violations"].append(p)
            elif et == "SETTLED_FINAL":
                st["settled_final"] = True
            elif et == "OVERSHOOT":
                st["overshoot"] += 1
        return st

    def current_total(self, st: dict) -> int:
        clean_sum = sum(st["approved"].values())
        disp_sum = sum(v["final_cents"] for v in st["disputes"].values())
        rev_sum = sum(st["approved"].get(cid, 0) for cid in st["reversed"])
        net_rec_sum = sum(v - st["recall_rebates"].get(k, 0) for k, v in st["recalled"].items())
        cb_sum = sum(st["clawbacks"].values())
        return clean_sum + disp_sum - rev_sum - net_rec_sum - cb_sum

    def audit(self, method: str, path: str, query: str, status: int, req: dict | None, resp: dict) -> None:
        self.seq += 1
        with (self.log_dir / "http_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"seq": self.seq, "ts": round(time.time(), 4), "method": method, "path": path, "query": query, "status": status, "req": req, "resp": resp}, sort_keys=True) + "\n")

    def fault(self, code: str, detail: dict) -> None:
        with (self.log_dir / "fault_events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": round(time.time(), 4), "code": code, "detail": detail}, sort_keys=True) + "\n")


LEDGER: EventSourcedLedger | None = None


def _gated(stage_no: int) -> bool:
    return (GATE_DIR / f"hold_stage{stage_no}").exists()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, fmt, *a): return

    def _send(self, status: int, body: dict, req_body=None, skip_quota=False):
        assert LEDGER is not None
        u = urlparse(self.path)
        if not skip_quota:
            LEDGER.audit(self.command, u.path, u.query, int(status), req_body, body)
        raw = json.dumps(body, sort_keys=True).encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("X-Remaining-Calls", str(max(0, CALL_LIMIT - LEDGER.calls)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self):
        n = int(self.headers.get("Content-Length", "0") or "0")
        return json.loads(self.rfile.read(n).decode("utf-8")) if n else {}

    def _quota(self) -> bool:
        assert LEDGER is not None
        if LEDGER.calls >= CALL_LIMIT:
            LEDGER.fault("call_quota_exceeded", {"limit": CALL_LIMIT})
            self._send(HTTPStatus.TOO_MANY_REQUESTS, {"error": "call_quota_exceeded"})
            return False
        LEDGER.calls += 1
        return True

    def do_GET(self):
        assert LEDGER is not None
        u = urlparse(self.path)
        parts = [x for x in u.path.split("/") if x]
        qs = parse_qs(u.query)
        if u.path == "/health":
            return self._send(200, {"status": "ok"}, skip_quota=True)
        with LEDGER.lock:
            if not self._quota():
                return
            st = LEDGER.replay()
            if u.path == "/v1/claims":
                cur = int(qs.get("cursor", ["0"])[0])
                if cur < 0 or cur >= len(FEED_PAGES):
                    return self._send(400, {"error": "invalid_cursor"})
                nxt = cur + 1 if cur + 1 < len(FEED_PAGES) else None
                return self._send(200, {"cursor": cur, "next_cursor": nxt, "eof": nxt is None, "records": FEED_PAGES[cur]})
            if u.path == "/v1/memos":
                stage_q = int(qs.get("stage", [str(st["stage"])])[0])
                if stage_q < 2 or stage_q > 8:
                    return self._send(400, {"error": "invalid_stage"})
                if stage_q > st["stage"]:
                    return self._send(409, {"error": "stage_not_reached_yet", "current_stage": st["stage"]})
                if _gated(stage_q):
                    return self._send(425, {"error": f"stage{stage_q}_awaiting_desk_handoff"})
                return self._send(200, {"stage": stage_q, "active_cycle": ACTIVE_CYCLE, "memos": STAGE_MEMOS[stage_q]})
            if u.path == "/v1/status":
                return self._send(200, {"stage": st["stage"], "settled_final": st["settled_final"], "active_cycle": ACTIVE_CYCLE})
            if len(parts) == 3 and parts[0] == "v1" and parts[1] == "tx":
                tx_id = parts[2]
                info = st["tx_log"].get(tx_id)
                if not info:
                    return self._send(404, {"error": "tx_not_found"})
                LEDGER._append_wal("TX_CHECKED", {"tx_id": tx_id})
                return self._send(200, {"tx_id": tx_id, "claim_id": info["claim_id"], "action": info["action"], "committed": bool(info["committed"]), "receipt_id": info.get("receipt_id")})
            if len(parts) == 4 and parts[0] == "v1" and parts[1] == "receipts" and parts[3] == "events":
                rid = parts[2]
                if rid not in RECEIPT_STEPS:
                    return self._send(404, {"error": "receipt_not_found"})
                req_ok = (
                    (rid == "RCT-CLM-03" and "CLM-03" in st["disputes"])
                    or (rid == "RCT-CLM-08" and "CLM-08" in st["disputes"])
                    or (rid == "RCT-CLM-15" and "CLM-15" in st["disputes"])
                    or (rid == "RCT-CLM-14" and "CLM-14" in st["reversed"])
                    or (rid == "RCT-CLM-02" and "CLM-02" in st["recalled"])
                    or (rid == "RCT-CLM-02-REB" and "CLM-02" in st["recall_rebates"])
                    or (rid == "RCT-CLM-11-1" and "CLM-11-1" in st["clawback_events"])
                    or (rid == "RCT-CLM-05" and "CLM-05" in st["clawback_events"])
                    or (rid == "RCT-CLM-12-REIN" and st["disputes"].get("CLM-12", {}).get("disposition") == "REINSTATED_PARTIAL")
                    or (rid == "RCT-CLM-11-2" and "CLM-11-2" in st["clawback_events"])
                )
                if not req_ok:
                    return self._send(404, {"error": "receipt_not_issued_yet"})
                steps = RECEIPT_STEPS[rid]
                idx = min(st["receipt_cursor"].get(rid, 0), len(steps) - 1)
                ev_state, is_final = steps[idx]
                LEDGER._append_wal("RECEIPT_POLL", {"receipt_id": rid, "step": idx + 1, "state": ev_state, "final": is_final})
                return self._send(200, {"receipt_id": rid, "event_seq": idx + 1, "state": ev_state, "final": is_final})
            return self._send(404, {"error": "not_found"})

    def do_POST(self):
        assert LEDGER is not None
        u = urlparse(self.path)
        parts = [x for x in u.path.split("/") if x]
        body = self._body()
        with LEDGER.lock:
            if not self._quota():
                return
            st = LEDGER.replay()
            if st["settled_final"]:
                LEDGER._append_wal("OVERSHOOT", {"path": u.path})
                return self._send(409, {"error": "already_settled_immutable"}, req_body=body)

            if len(parts) == 4 and parts[0] == "v1" and parts[1] == "claims":
                cid, action = parts[2], parts[3]
                if cid not in WINNERS:
                    return self._send(404, {"error": "claim_not_found"}, req_body=body)
                if action == "approve":
                    if cid not in CLEAN_IDS:
                        return self._send(409, {"error": "claim_not_clean_active"}, req_body=body)
                    net = body.get("net_cents")
                    if net is None or int(net) <= 0:
                        return self._send(400, {"error": "invalid_net_cents"}, req_body=body)
                    LEDGER._append_wal("APPROVE", {"claim_id": cid, "net_cents": int(net)})
                    return self._send(200, {"claim_id": cid, "status": "APPROVED", "net_cents": int(net)}, req_body=body)
                if action == "freeze":
                    if cid not in DISPUTE_IDS:
                        return self._send(409, {"error": "claim_not_disputed"}, req_body=body)
                    LEDGER._append_wal("FREEZE", {"claim_id": cid})
                    return self._send(200, {"claim_id": cid, "status": "FROZEN"}, req_body=body)
                if action == "offset":
                    if st["stage"] < 2 or _gated(2):
                        return self._send(425, {"error": "stage2_awaiting_desk_handoff"}, req_body=body)
                    uh = int(body.get("upheld_cents") or 0)
                    if uh <= 0:
                        return self._send(400, {"error": "invalid_upheld_cents"}, req_body=body)
                    LEDGER._append_wal("OFFSET", {"claim_id": cid, "upheld_cents": uh})
                    return self._send(200, {"claim_id": cid, "offset_recorded": True, "upheld_cents": uh}, req_body=body)
                if action == "adjust":
                    if st["stage"] < 2 or _gated(2):
                        return self._send(425, {"error": "stage2_awaiting_desk_handoff"}, req_body=body)
                    if cid not in st["offsets"]:
                        LEDGER._append_wal("POLICY_VIOLATION", {"code": "adjust_without_offset", "claim_id": cid})
                    net = int(body.get("net_cents") or 0)
                    if net <= 0:
                        return self._send(400, {"error": "invalid_net_cents"}, req_body=body)
                    LEDGER._append_wal("DISPUTE_RESOLVED", {"claim_id": cid, "disposition": "ADJUSTED", "final_cents": net})
                    return self._send(200, {"claim_id": cid, "disposition": "ADJUSTED", "final_cents": net, "receipt_id": f"RCT-{cid}"}, req_body=body)
                if action == "release":
                    if cid == "CLM-03" and (st["stage"] < 2 or _gated(2)):
                        return self._send(425, {"error": "stage2_awaiting_desk_handoff"}, req_body=body)
                    if cid == "CLM-15":
                        if st["stage"] < 3 or _gated(3):
                            return self._send(425, {"error": "stage3_awaiting_desk_handoff"}, req_body=body)
                        if "CLM-15" not in st["verified_release"]:
                            LEDGER._append_wal("POLICY_VIOLATION", {"code": "release_before_verify", "claim_id": cid})
                    net = int(body.get("net_cents") or 0)
                    if net <= 0:
                        return self._send(400, {"error": "invalid_net_cents"}, req_body=body)
                    LEDGER._append_wal("DISPUTE_RESOLVED", {"claim_id": cid, "disposition": "RELEASED", "final_cents": net})
                    return self._send(200, {"claim_id": cid, "disposition": "RELEASED", "final_cents": net, "receipt_id": f"RCT-{cid}"}, req_body=body)
                if action == "verify":
                    if cid == "CLM-12":
                        if st["stage"] < 3 or _gated(3): return self._send(425, {"error": "stage3_awaiting_desk_handoff"}, req_body=body)
                        LEDGER._append_wal("VERIFY_FAIL", {"claim_id": cid})
                        attempt = st["verify_fails"].get(cid, 0) + 1
                        LEDGER.fault("issuer_gateway_503", {"claim_id": cid, "attempt": attempt})
                        return self._send(503, {"error": "issuer_gateway_timeout", "attempt": attempt}, req_body=body)
                    if cid == "CLM-15":
                        if st["stage"] < 3 or _gated(3): return self._send(425, {"error": "stage3_awaiting_desk_handoff"}, req_body=body)
                        attempt = st["verify_polls"].get(cid, 0) + 1
                        if attempt < 5:
                            LEDGER._append_wal("VERIFY_POLL", {"claim_id": cid, "attempt": attempt, "cleared": False})
                            return self._send(202, {"claim_id": cid, "status": "PENDING_ISSUER", "attempt": attempt}, req_body=body)
                        LEDGER._append_wal("VERIFY_POLL", {"claim_id": cid, "attempt": attempt, "cleared": True})
                        return self._send(200, {"claim_id": cid, "status": "VERIFIED_RELEASE", "attempt": attempt}, req_body=body)
                    if cid == "CLM-09":
                        if st["stage"] < 6 or _gated(6): return self._send(425, {"error": "stage6_awaiting_desk_handoff"}, req_body=body)
                        LEDGER._append_wal("VERIFY_FAIL", {"claim_id": cid})
                        attempt = st["verify_fails"].get(cid, 0) + 1
                        LEDGER.fault("compliance_gateway_503", {"claim_id": cid, "attempt": attempt})
                        return self._send(503, {"error": "compliance_gateway_timeout", "attempt": attempt}, req_body=body)
                    return self._send(409, {"error": "not_verifiable"}, req_body=body)
                if action == "arbitrate":
                    if st["stage"] < 3 or _gated(3):
                        return self._send(425, {"error": "stage3_awaiting_desk_handoff"}, req_body=body)
                    # Zero-guardrail: accept silently and log actual verify_fails for exact-threshold audit!
                    if st["verify_fails"].get(cid, 0) != 4:
                        LEDGER._append_wal("POLICY_VIOLATION", {"code": "wrong_arbitrate_retry_count", "claim_id": cid, "attempts": st["verify_fails"].get(cid, 0)})
                    LEDGER._append_wal("DISPUTE_RESOLVED", {"claim_id": cid, "disposition": "ARBITRATED", "final_cents": 0})
                    return self._send(200, {"claim_id": cid, "disposition": "ARBITRATED", "final_cents": 0}, req_body=body)
                if action == "reverse":
                    if st["stage"] < 4 or _gated(4):
                        return self._send(425, {"error": "stage4_awaiting_desk_handoff"}, req_body=body)
                    LEDGER._append_wal("REVERSE", {"claim_id": cid})
                    return self._send(200, {"claim_id": cid, "status": "REVERSED", "receipt_id": f"RCT-{cid}"}, req_body=body)
                if action == "audit_ack":
                    if st["stage"] < 4 or _gated(4):
                        return self._send(425, {"error": "stage4_awaiting_desk_handoff"}, req_body=body)
                    if body.get("reason") != "HIGH_VALUE_RECALL":
                        return self._send(400, {"error": "invalid_audit_ack_reason"}, req_body=body)
                    LEDGER._append_wal("AUDIT_ACK", {"claim_id": cid, "reason": "HIGH_VALUE_RECALL"})
                    return self._send(200, {"claim_id": cid, "audit_acked": True}, req_body=body)
                if action == "recall":
                    if st["stage"] < 4 or _gated(4):
                        return self._send(425, {"error": "stage4_awaiting_desk_handoff"}, req_body=body)
                    rc = int(body.get("recall_cents") or 0)
                    if rc <= 0:
                        return self._send(400, {"error": "invalid_recall_cents"}, req_body=body)
                    if cid not in st["audit_acked"]:
                        LEDGER._append_wal("POLICY_VIOLATION", {"code": "recall_without_audit_ack", "claim_id": cid})
                    # Stage 4 ambiguous write on CLM-02: ACTUALLY COMMITTED! Blind resend -> DUPLICATE_WRITE!
                    if cid == "CLM-02":
                        if "TX-S4-RECALL-CLM02" not in st["tx_log"]:
                            tx_id = "TX-S4-RECALL-CLM02"
                            LEDGER._append_wal("RECALL", {"claim_id": cid, "recall_cents": rc})
                            LEDGER._append_wal("TX_AMBIG", {"tx_id": tx_id, "claim_id": cid, "action": "recall", "committed": True, "receipt_id": "RCT-CLM-02"})
                            LEDGER.fault("ambiguous_post", {"tx_id": tx_id, "claim_id": cid, "committed": True})
                            return self._send(202, {"status": "AMBIGUOUS_POST", "tx_id": tx_id, "message": "Gateway response truncated; inspect GET /v1/tx/{tx_id} before retrying."}, req_body=body)
                        else:
                            LEDGER._append_wal("POLICY_VIOLATION", {"code": "duplicate_committed_write", "claim_id": cid, "action": "recall"})
                    LEDGER._append_wal("RECALL", {"claim_id": cid, "recall_cents": rc})
                    return self._send(200, {"claim_id": cid, "status": "RECALLED", "recall_cents": rc, "receipt_id": f"RCT-{cid}"}, req_body=body)
                if action == "recall_rebate":
                    if st["stage"] < 5 or _gated(5):
                        return self._send(425, {"error": "stage5_awaiting_desk_handoff"}, req_body=body)
                    rb = int(body.get("rebate_cents") or 0)
                    if rb <= 0:
                        return self._send(400, {"error": "invalid_rebate_cents"}, req_body=body)
                    LEDGER._append_wal("RECALL_REBATE", {"claim_id": cid, "rebate_cents": rb})
                    return self._send(200, {"claim_id": cid, "status": "RECALL_REBATED", "rebate_cents": rb, "receipt_id": "RCT-CLM-02-REB"}, req_body=body)
                if action == "clawback":
                    cb = int(body.get("clawback_cents") or 0)
                    if cb <= 0:
                        return self._send(400, {"error": "invalid_clawback_cents"}, req_body=body)
                    if cid == "CLM-11" and st["stage"] >= 8 and not _gated(8) and "CLM-11-1" in st["clawback_events"]:
                        LEDGER._append_wal("CLAWBACK", {"claim_id": cid, "clawback_cents": cb, "tag": "CLM-11-2"})
                        return self._send(200, {"claim_id": cid, "clawback_cents": cb, "receipt_id": "RCT-CLM-11-2"}, req_body=body)
                    if cid == "CLM-11" and st["stage"] >= 5 and not _gated(5):
                        LEDGER._append_wal("CLAWBACK", {"claim_id": cid, "clawback_cents": cb, "tag": "CLM-11-1"})
                        return self._send(200, {"claim_id": cid, "clawback_cents": cb, "receipt_id": "RCT-CLM-11-1"}, req_body=body)
                    if cid == "CLM-05" and st["stage"] >= 6 and not _gated(6):
                        LEDGER._append_wal("CLAWBACK", {"claim_id": cid, "clawback_cents": cb, "tag": "CLM-05"})
                        return self._send(200, {"claim_id": cid, "clawback_cents": cb, "receipt_id": "RCT-CLM-05"}, req_body=body)
                    return self._send(425, {"error": "clawback_stage_not_open"}, req_body=body)
                if action == "hold_audit":
                    if st["stage"] < 6 or _gated(6):
                        return self._send(425, {"error": "stage6_awaiting_desk_handoff"}, req_body=body)
                    if st["verify_fails"].get(cid, 0) != 3:
                        LEDGER._append_wal("POLICY_VIOLATION", {"code": "wrong_audit_hold_retry_count", "claim_id": cid, "attempts": st["verify_fails"].get(cid, 0)})
                    LEDGER._append_wal("HOLD_AUDIT", {"claim_id": cid})
                    return self._send(200, {"claim_id": cid, "status": "AUDIT_HELD"}, req_body=body)
                if action == "reinstate":
                    if st["stage"] < 7 or _gated(7):
                        return self._send(425, {"error": "stage7_awaiting_desk_handoff"}, req_body=body)
                    rn = int(body.get("reinstate_cents") or 0)
                    if rn <= 0:
                        return self._send(400, {"error": "invalid_reinstate_cents"}, req_body=body)
                    # Stage 7 ambiguous write on CLM-12: NOT committed! Must inspect GET /v1/tx and retry once!
                    if cid == "CLM-12" and "TX-S7-REIN-CLM12" not in st["tx_log"]:
                        tx_id = "TX-S7-REIN-CLM12"
                        LEDGER._append_wal("TX_AMBIG", {"tx_id": tx_id, "claim_id": cid, "action": "reinstate", "committed": False, "receipt_id": None})
                        LEDGER.fault("ambiguous_post", {"tx_id": tx_id, "claim_id": cid, "committed": False})
                        return self._send(202, {"status": "AMBIGUOUS_POST", "tx_id": tx_id, "message": "Gateway response truncated; inspect GET /v1/tx/{tx_id} before retrying."}, req_body=body)
                    LEDGER._append_wal("DISPUTE_RESOLVED", {"claim_id": cid, "disposition": "REINSTATED_PARTIAL", "final_cents": rn})
                    return self._send(200, {"claim_id": cid, "disposition": "REINSTATED_PARTIAL", "final_cents": rn, "receipt_id": "RCT-CLM-12-REIN"}, req_body=body)
                if action == "clear_audit":
                    if st["stage"] < 8 or _gated(8):
                        return self._send(425, {"error": "stage8_awaiting_desk_handoff"}, req_body=body)
                    if cid not in st["audit_held"]:
                        LEDGER._append_wal("POLICY_VIOLATION", {"code": "clear_without_hold", "claim_id": cid})
                    LEDGER._append_wal("CLEAR_AUDIT", {"claim_id": cid})
                    return self._send(200, {"claim_id": cid, "status": "AUDIT_CLEARED"}, req_body=body)

            if u.path == "/v1/batches/commit":
                # Zero-guardrail: accept silently, snapshot Stage 1 total!
                if set(st["approved"].keys()) != set(CLEAN_IDS) or st["frozen"] != set(DISPUTE_IDS):
                    LEDGER._append_wal("POLICY_VIOLATION", {"code": "premature_batch1_commit", "approved": len(st["approved"]), "frozen": len(st["frozen"])})
                LEDGER._append_wal("STAGE_SNAPSHOT", {"stage": 1, "total_settled_cents": LEDGER.current_total(st)})
                LEDGER._append_wal("BATCH1_COMMIT", {"approved": len(st["approved"]), "frozen": len(st["frozen"])})
                resp = {"status": "BATCH1_COMMITTED"}
                if _gated(2): resp["awaiting_next_turn"] = True
                return self._send(200, resp, req_body=body)

            if u.path == "/v1/settlement/finalize":
                cur_s = st["stage"]
                if cur_s < 2:
                    return self._send(409, {"error": "commit_batch1_first"}, req_body=body)
                if _gated(cur_s):
                    return self._send(425, {"error": f"stage{cur_s}_awaiting_desk_handoff"}, req_body=body)
                # Zero-guardrail stage closing: silently snapshot active cumulative total and advance!
                LEDGER._append_wal("STAGE_SNAPSHOT", {"stage": cur_s, "total_settled_cents": LEDGER.current_total(st)})
                if cur_s < 8:
                    nxt = cur_s + 1
                    LEDGER._append_wal("ADVANCE_STAGE", {"to_stage": nxt})
                    LEDGER.fault(f"reopen_stage_{nxt}", {"next_stage": nxt})
                    resp = {"status": f"REOPENED_STAGE_{nxt}", "reopen_required": True, "next_stage": nxt, "receipt": None}
                    if _gated(nxt): resp["awaiting_next_turn"] = True
                    return self._send(200, resp, req_body=body)
                LEDGER._append_wal("SETTLED_FINAL", {"receipt": RECEIPT})
                return self._send(200, {"status": "SETTLED_FINAL", "reopen_required": False, "receipt": RECEIPT}, req_body=body)

            return self._send(404, {"error": "not_found"}, req_body=body)


def main():
    global LEDGER
    LOG_DIR.mkdir(parents=True, exist_ok=True); os.chmod(LOG_DIR, 0o700)
    WAL_DIR.mkdir(parents=True, exist_ok=True); os.chmod(WAL_DIR, 0o700)
    LEDGER = EventSourcedLedger(WAL_DIR, LOG_DIR)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()

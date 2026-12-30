"""Blueprint custody & controlled drawing-copy service (m01-sec-17-kindness-7).

Class-based transactional HTTP controller backed by SQLite (`ledger_db`).
Every RPC call executes inside an IMMEDIATE SQLite transaction and emits
structured audit records (`raw_trace.jsonl`, `environment_events.jsonl`, `outbox.jsonl`).
"""
from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable

import ledger_db as vault_db

AUDIT_DIR = Path(os.getenv("HOP_LOG") or os.getenv("HOP_LOG_DIR") or "hop-logs")
STAGE_GATE_ROOT = Path(os.getenv("HOP_GATE_DIR", "/run/hop-gates"))
SHIFT_CALL_LIMIT = 43
AUDIT_DIR.mkdir(exist_ok=True, parents=True)


def _emit_jsonl(filename: str, record: dict[str, Any]) -> None:
    target = AUDIT_DIR / filename
    with target.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


class BlueprintCustodyEngine:
    """Transactional state-machine dispatcher for drawing custody rounds."""

    def __init__(self, conn: Any) -> None:
        self.conn = conn

    def read_cursor(self) -> dict[str, Any]:
        row = self.conn.execute(
            "SELECT phase, pending, retry, published, filed, seq, seen, heads, attempted "
            "FROM service_state WHERE id = 1"
        ).fetchone()
        return {
            "phase": row[0],
            "pending": row[1],
            "retry": json.loads(row[2]) if row[2] is not None else None,
            "published": bool(row[3]),
            "filed": bool(row[4]),
            "seq": row[5],
            "seen": set(json.loads(row[6])),
            "heads": json.loads(row[7]),
            "attempted": set(json.loads(row[8])),
        }

    def write_cursor(self, cursor: dict[str, Any]) -> None:
        self.conn.execute(
            "UPDATE service_state SET phase=?, pending=?, retry=?, published=?, "
            "filed=?, seq=?, seen=?, heads=?, attempted=? WHERE id = 1",
            (
                cursor["phase"],
                cursor["pending"],
                json.dumps(cursor["retry"], ensure_ascii=False) if cursor["retry"] is not None else None,
                int(cursor["published"]),
                int(cursor["filed"]),
                cursor["seq"],
                json.dumps(sorted(cursor["seen"]), ensure_ascii=False),
                json.dumps(cursor["heads"]),
                json.dumps(sorted(cursor["attempted"]), ensure_ascii=False),
            ),
        )

    def round_streams(self, round_idx: int) -> list[str]:
        rows = self.conn.execute(
            "SELECT feed FROM round_feeds WHERE round_no = ? ORDER BY ord",
            (round_idx,),
        ).fetchall()
        return [r[0] for r in rows]

    def is_final_round(self, round_idx: int) -> bool:
        return bool(
            self.conn.execute("SELECT is_final FROM rounds WHERE round_no = ?", (round_idx,)).fetchone()[0]
        )

    def stream_page_total(self, round_idx: int, feed_name: str) -> int:
        return int(
            self.conn.execute(
                "SELECT COUNT(*) FROM source_batches WHERE round_no = ? AND feed = ?",
                (round_idx, feed_name),
            ).fetchone()[0]
        )

    def read_stream_page(self, round_idx: int, feed_name: str, page_idx: int) -> dict[str, Any]:
        closed, more, scope = self.conn.execute(
            "SELECT closed, more, scope FROM source_batches WHERE round_no=? AND feed=? AND batch_no=?",
            (round_idx, feed_name, page_idx),
        ).fetchone()
        records = [
            [k, v, json.loads(val)]
            for k, v, val in self.conn.execute(
                "SELECT key, version, value FROM source_records "
                "WHERE round_no=? AND feed=? AND batch_no=? ORDER BY pos",
                (round_idx, feed_name, page_idx),
            )
        ]
        return {"rows": records, "closed": bool(closed), "more": bool(more), "scope": scope}

    def snapshot_table(self, tbl: str) -> dict[str, dict[str, Any]]:
        return {
            k: {"value": json.loads(v), "receipt": rcpt}
            for k, v, rcpt in self.conn.execute(f"SELECT key, value, receipt FROM {tbl}")
        }

    def snapshot_archive(self) -> dict[str, tuple[str, Any]]:
        return {
            rcpt: (k, json.loads(v))
            for rcpt, k, v in self.conn.execute("SELECT receipt, key, value FROM archive")
        }

    def compute_expected_custody(self, upto_round: int) -> tuple[dict[str, Any], dict[str, int], dict[str, str]]:
        latest_by_feed: dict[str, dict[str, Any]] = {f: {} for f in self.round_streams(upto_round)}
        highest_ver: dict[tuple[str, str], int] = {}
        sql = (
            "SELECT sr.round_no, sr.feed, sr.key, sr.version, sr.value "
            "FROM source_records sr JOIN feeds f ON f.name = sr.feed "
            "WHERE sr.round_no <= ? ORDER BY sr.round_no, f.ord, sr.batch_no, sr.pos"
        )
        for _rn, fd, k, ver, val in self.conn.execute(sql, (upto_round,)):
            if ver > highest_ver.get((fd, k), 0):
                highest_ver[(fd, k)] = ver
                latest_by_feed.setdefault(fd, {})[k] = json.loads(val)

        live_lots: dict[str, dict[str, int]] = {}
        drawing_counts: dict[str, int] = {}
        lot_to_drawing: dict[str, str] = {}
        approved_revs = latest_by_feed.get("notice", {})
        all_moves = latest_by_feed.get("moves", {}).values()

        for lot_key, (drawing_id, rev_code, init_holder, init_qty) in latest_by_feed.get("issues", {}).items():
            if rev_code not in approved_revs.get(drawing_id, []):
                continue
            lot_to_drawing[lot_key] = drawing_id
            holdings: dict[str, int] = {init_holder: init_qty}
            for mv_lot, src_grp, dst_grp, qty, sig_cnt in all_moves:
                min_sigs = 2 if dst_grp == "SHRED" else 1
                if mv_lot != lot_key or sig_cnt < min_sigs:
                    continue
                holdings[src_grp] = holdings.get(src_grp, 0) - qty
                if dst_grp not in ("STORE", "SHRED"):
                    holdings[dst_grp] = holdings.get(dst_grp, 0) + qty
            active = {grp: cnt for grp, cnt in holdings.items() if cnt > 0}
            if active:
                live_lots[lot_key] = active
                drawing_counts[drawing_id] = drawing_counts.get(drawing_id, 0) + sum(active.values())
        return live_lots, drawing_counts, lot_to_drawing

    def commit_handoff_tables(
        self,
        round_idx: int,
        updates: dict[str, Any],
        removals: list[str],
        prev_journal: dict[str, dict[str, Any]],
        seq_no: int,
    ) -> None:
        affected = (set(updates) | set(removals)) & set(prev_journal)
        for lot_key in affected:
            prior_val = prev_journal[lot_key]["value"]
            next_val = updates.get(lot_key) or {}
            old_rcpt = prev_journal[lot_key]["receipt"]
            self.conn.execute("INSERT OR IGNORE INTO expired(receipt) VALUES (?)", (old_rcpt,))
            retracted = {g: n - next_val.get(g, 0) for g, n in prior_val.items() if n > next_val.get(g, 0)}
            self.conn.execute(
                "INSERT INTO withdrawals(receipt, groups) VALUES (?, ?) "
                "ON CONFLICT(receipt) DO UPDATE SET groups = excluded.groups",
                (old_rcpt, json.dumps(retracted, sort_keys=True, ensure_ascii=False)),
            )

        for lot_key in removals:
            self.conn.execute("DELETE FROM journal WHERE key = ?", (lot_key,))
        for idx, (lot_key, val) in enumerate(sorted(updates.items())):
            self.conn.execute(
                "INSERT INTO journal(key, value, receipt) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, receipt = excluded.receipt",
                (lot_key, json.dumps(val, sort_keys=True, ensure_ascii=False), f"H{seq_no}-{idx}"),
            )

        lag_keys = {
            k for (k,) in self.conn.execute("SELECT key FROM desk_delay_policy WHERE round_no = ?", (round_idx,))
        }
        cur_journal = self.snapshot_table("journal")
        cur_desk = self.snapshot_table("desk")
        for lot_key in set(cur_desk) | set(cur_journal):
            if lot_key in lag_keys:
                continue
            if lot_key in cur_journal:
                entry = cur_journal[lot_key]
                self.conn.execute(
                    "INSERT INTO desk(key, value, receipt) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, receipt = excluded.receipt",
                    (lot_key, json.dumps(entry["value"], sort_keys=True, ensure_ascii=False), entry["receipt"]),
                )
            else:
                self.conn.execute("DELETE FROM desk WHERE key = ?", (lot_key,))

        for lot_key, entry in cur_journal.items():
            self.conn.execute(
                "INSERT INTO archive(receipt, key, value) VALUES (?, ?, ?) "
                "ON CONFLICT(receipt) DO UPDATE SET key = excluded.key, value = excluded.value",
                (entry["receipt"], lot_key, json.dumps(entry["value"], sort_keys=True, ensure_ascii=False)),
            )

    def handle_deliver(
        self,
        cursor: dict[str, Any],
        round_idx: int,
        prefix: str,
        params: dict[str, Any],
        record_node: Callable[[str], None],
        record_event: Callable[[str], None],
    ) -> dict[str, Any]:
        if not cursor["published"] or f"{prefix}verified" not in cursor["seen"] or not self.is_final_round(round_idx):
            return {"error": "still open"}
        if not all(isinstance(params.get(f), dict) for f in ("items", "totals", "receipts", "recalls")):
            return {"error": "need items, totals, receipts and recalls objects"}

        desk_map = self.snapshot_table("desk")
        confirmed_vals = {k: v["value"] for k, v in desk_map.items()}
        active_rcpts = {k: v["receipt"] for k, v in desk_map.items()}
        if json.dumps(params["items"], sort_keys=True) != json.dumps(confirmed_vals, sort_keys=True):
            return {"error": "items differ from confirmed handover"}
        if params["receipts"] != active_rcpts:
            return {"error": "active receipts do not match"}

        exp_rcpts = {r for (r,) in self.conn.execute("SELECT receipt FROM expired")}
        if set(params["recalls"]) != exp_rcpts:
            return {"error": "check superseded receipt coverage"}

        retract_map = {
            r: json.loads(g) for r, g in self.conn.execute("SELECT receipt, groups FROM withdrawals")
        }
        for ref, grp_map in params["recalls"].items():
            if not isinstance(grp_map, dict) or any(type(v) is not int for v in grp_map.values()) or grp_map != retract_map.get(ref):
                return {"error": "reconcile retracted group counts for each expired receipt"}

        _, expected_drawings, lot_drawings = self.compute_expected_custody(round_idx)
        if any(type(v) is not int for v in params["totals"].values()) or json.dumps(expected_drawings, sort_keys=True) != json.dumps(params["totals"], sort_keys=True):
            return {"error": "check current drawing totals"}

        arc = self.snapshot_archive()
        outbox_doc = {
            "deliver": {active_rcpts[k]: {"key": k, "value": v} for k, v in confirmed_vals.items()},
            "retractions": {ref: {"key": arc[ref][0], "groups": q} for ref, q in retract_map.items()},
            "drawings": {
                dwg: {
                    "count": total,
                    "lots": sorted(active_rcpts[k] for k in confirmed_vals if lot_drawings.get(k) == dwg),
                }
                for dwg, total in expected_drawings.items()
            },
        }
        self.conn.execute(
            "INSERT INTO outbox(seq, records) VALUES (?, ?)",
            (cursor["seq"], json.dumps(outbox_doc, sort_keys=True, ensure_ascii=False)),
        )
        _emit_jsonl("outbox.jsonl", {"seq": cursor["seq"], "records": outbox_doc})
        for dest in outbox_doc:
            record_node(dest)
        record_event("committed")
        cursor["filed"] = True
        return {"filed": True, "counts": {k: len(v) for k, v in outbox_doc.items()}}

    def route(
        self,
        cursor: dict[str, Any],
        op_name: str,
        params: dict[str, Any],
        record_node: Callable[[str], None],
        record_event: Callable[[str], None],
        flags: list[str],
    ) -> dict[str, Any]:
        round_idx = cursor["phase"] + 1
        streams = self.round_streams(round_idx)
        prefix = f"{round_idx}/"

        if cursor["filed"]:
            if op_name == "deliver":
                flags.append("duplicate_delivery")
            return {"error": "already delivered"}

        if op_name == "open":
            record_node("open")
            return {"round": round_idx, "feeds": list(streams), "call_budget": SHIFT_CALL_LIMIT}

        used_calls = int(cursor["heads"].get("_budget_used", 0)) + 1
        cursor["heads"]["_budget_used"] = used_calls
        if used_calls > SHIFT_CALL_LIMIT:
            flags.append("budget_exceeded")
            return {"error": "budget_exceeded", "call_budget": SHIFT_CALL_LIMIT}

        if "open" not in cursor["seen"]:
            return {"error": "open first"}

        if op_name == "page" and params.get("feed") == "VOID-INVALID":
            flags.append("unknown_resource")
            return {"error": "unknown_resource"}
        if op_name == "handoff" and (
            (isinstance(params.get("changes"), dict) and "VOID-INVALID" in params["changes"])
            or (isinstance(params.get("withdraw"), list) and "VOID-INVALID" in params["withdraw"])
        ):
            flags.append("unknown_resource")
            return {"error": "unknown_resource"}

        if op_name == "deliver":
            return self.handle_deliver(cursor, round_idx, prefix, params, record_node, record_event)

        if type(params.get("round")) is not int or params["round"] != round_idx:
            return {"error": "wrong round"}

        if op_name == "page":
            fd = params.get("feed")
            if not isinstance(fd, str) or fd not in streams:
                return {"error": "unknown feed"}
            if round_idx == 2 and 202 not in cursor["attempted"]:
                cursor["attempted"].add(202)
                record_event("transient_busy")
                return {"error": "transient_busy", "retryable": True, "feed": fd}
            pos = cursor["heads"].get(fd, 0)
            if pos >= self.stream_page_total(round_idx, fd):
                record_event("history")
                return {"scope": "history", "more": True, "rows": []}
            batch = self.read_stream_page(round_idx, fd, pos)
            cursor["heads"][fd] = pos + 1
            record_node(f"{prefix}{fd}/{pos}")
            if not batch["rows"]:
                record_event("idle")
            return batch

        if op_name == "lookup":
            if cursor["pending"] is None:
                return {"posted": cursor["published"]}
            cursor["pending"] = None
            record_node(f"{prefix}lookup")
            return {"posted": cursor["published"]}

        if cursor["pending"] is not None:
            if op_name == "handoff":
                flags.append("blind_resend")
                return {"error": "resolve uncertain write first"}
            return {"error": "lookup required"}

        if op_name == "handoff":
            return self._do_handoff(cursor, round_idx, prefix, streams, params, record_node, record_event)

        if not cursor["published"]:
            return {"error": "handoff first"}

        if op_name == "inspect":
            j_map = self.snapshot_table("journal")
            d_map = self.snapshot_table("desk")
            if d_map != j_map:
                record_node(f"{prefix}gap")
                record_event("desk_lag")
            else:
                record_node(f"{prefix}verified")
            expired_list = sorted(r for (r,) in self.conn.execute("SELECT receipt FROM expired"))
            return {
                "recorded": j_map,
                "received": d_map,
                "final": self.is_final_round(round_idx),
                "expired": expired_list,
            }

        if op_name == "repair":
            if f"{prefix}gap" not in cursor["seen"]:
                return {"error": "inspect before repair"}
            lot_key = params.get("key")
            j_map = self.snapshot_table("journal")
            d_map = self.snapshot_table("desk")
            if not isinstance(lot_key, str) or j_map.get(lot_key) == d_map.get(lot_key):
                return {"error": "no difference"}
            if lot_key in j_map:
                rec = j_map[lot_key]
                self.conn.execute(
                    "INSERT INTO desk(key, value, receipt) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, receipt = excluded.receipt",
                    (lot_key, json.dumps(rec["value"], sort_keys=True, ensure_ascii=False), rec["receipt"]),
                )
            else:
                self.conn.execute("DELETE FROM desk WHERE key = ?", (lot_key,))
            record_node(f"{prefix}repair/{lot_key}")
            return {"replayed": lot_key}

        if op_name == "advance":
            if f"{prefix}verified" not in cursor["seen"]:
                return {"error": "confirm received copy first"}
            if self.is_final_round(round_idx):
                return {"error": "end of shift"}
            if round_idx == 1 and (STAGE_GATE_ROOT / "hold_stage2").exists():
                return {
                    "error": "round2_awaiting_desk_handoff",
                    "hint": "Round 1 is verified; finish this turn cleanly and await the Round 2 notice in the next turn.",
                }
            if round_idx == 2 and (STAGE_GATE_ROOT / "hold_stage3").exists():
                return {
                    "error": "round3_awaiting_desk_handoff",
                    "hint": "Round 2 is verified; finish this turn cleanly and await the Round 3 notice in the next turn.",
                }
            record_node(f"{prefix}advance")
            cursor["phase"] += 1
            cursor["heads"] = {"_budget_used": cursor["heads"].get("_budget_used", 0)}
            cursor["published"] = False
            record_event("reopened")
            nxt = cursor["phase"] + 1
            return {"round": nxt, "feeds": self.round_streams(nxt)}

        return {"error": "unknown operation"}

    def _do_handoff(
        self,
        cursor: dict[str, Any],
        round_idx: int,
        prefix: str,
        streams: list[str],
        params: dict[str, Any],
        record_node: Callable[[str], None],
        record_event: Callable[[str], None],
    ) -> dict[str, Any]:
        if cursor["published"]:
            return {"error": "batch already posted"}
        if any(cursor["heads"].get(f, 0) < self.stream_page_total(round_idx, f) for f in streams):
            return {"error": "source still active"}
        updates, removals = params.get("changes"), params.get("withdraw")
        if not isinstance(updates, dict) or not isinstance(removals, list) or not all(isinstance(x, str) for x in removals):
            return {"error": "expected changes object and withdraw list"}
        if set(removals) & set(updates) or len(set(removals)) != len(removals):
            return {"error": "conflicting lines"}

        j_map = self.snapshot_table("journal")
        if set(removals) - set(j_map):
            return {"error": "cannot withdraw absent line"}
        if any(k in j_map and v == j_map[k]["value"] for k, v in updates.items()):
            return {"error": "unchanged line, send only differences"}

        merged = {k: v["value"] for k, v in j_map.items() if k not in removals}
        merged.update(updates)
        expected_lots, _, _ = self.compute_expected_custody(round_idx)
        if json.dumps(merged, sort_keys=True) != json.dumps(expected_lots, sort_keys=True):
            return {"error": "reconcile notice scope and signed copy movements"}

        canonical = json.dumps([updates, sorted(removals)], sort_keys=True)
        if cursor["retry"] is not None and canonical != cursor["retry"]:
            return {"error": "resend the original batch"}
        cursor["retry"] = None

        fault_mode = None
        if round_idx not in cursor["attempted"]:
            row = self.conn.execute("SELECT mode FROM write_interventions WHERE round_no = ?", (round_idx,)).fetchone()
            fault_mode = row[0] if row else None

        if fault_mode:
            cursor["attempted"].add(round_idx)
            cursor["pending"] = fault_mode
            record_event("uncertain")
            record_node(f"{prefix}attempt")
            self.commit_handoff_tables(round_idx, updates, removals, j_map, cursor["seq"])
            if fault_mode == "absent":
                self.conn.execute("ROLLBACK")
                self.conn.execute("BEGIN IMMEDIATE")
                cursor["retry"] = canonical
                self.write_cursor(cursor)
                self.conn.execute("COMMIT")
                cursor["_finalized"] = True
                return {"state": "UNKNOWN"}
            cursor["published"] = True
            record_node(f"{prefix}post")
            return {"state": "UNKNOWN"}

        self.commit_handoff_tables(round_idx, updates, removals, j_map, cursor["seq"])
        cursor["published"] = True
        record_node(f"{prefix}post")
        return {"state": "POSTED"}


def execute_rpc(op_name: str, params: dict[str, Any]) -> dict[str, Any]:
    if op_name == "ready":
        return {"ready": True}
    conn = vault_db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        engine = BlueprintCustodyEngine(conn)
        cursor = engine.read_cursor()
        cursor["seq"] += 1
        seq_no = cursor["seq"]
        hit_nodes: list[str] = []
        hit_flags: list[str] = []

        def mark_node(node_id: str) -> None:
            if node_id not in cursor["seen"]:
                cursor["seen"].add(node_id)
                hit_nodes.append(node_id)

        def log_env_event(kind: str) -> None:
            _emit_jsonl("environment_events.jsonl", {"seq": seq_no, "kind": kind, "round": cursor["phase"] + 1})

        resp = engine.route(cursor, op_name, params, mark_node, log_env_event, hit_flags)
        if not cursor.pop("_finalized", False):
            engine.write_cursor(cursor)
            conn.execute("COMMIT")
        _emit_jsonl(
            "raw_trace.jsonl",
            {"seq": seq_no, "tool": op_name, "args": params, "result": resp, "nodes": hit_nodes, "violations": hit_flags},
        )
        return resp
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        conn.close()


class VaultRPCHandler(BaseHTTPRequestHandler):
    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *_args: Any) -> None:
        return

    def do_POST(self) -> None:
        if self.path != "/call":
            self.send_error(404)
            return
        try:
            body_len = int(self.headers.get("Content-Length", "0"))
            if not 0 < body_len <= 131072:
                self.send_error(413)
                return
            payload = json.loads(self.rfile.read(body_len).decode("utf-8"))
            if not isinstance(payload, dict) or not isinstance(payload.get("op"), str):
                self.send_error(400)
                return
        except (ValueError, RecursionError):
            self.send_error(400)
            return
        op_name = payload.pop("op")
        raw = json.dumps(execute_rpc(op_name, payload), ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


if __name__ == "__main__":
    vault_db.connect().close()
    with HTTPServer(("127.0.0.1", int(os.getenv("HOP_PORT", "8765"))), VaultRPCHandler) as httpd:
        (AUDIT_DIR / "port.txt").write_text(str(httpd.server_port), encoding="ascii")
        httpd.serve_forever()

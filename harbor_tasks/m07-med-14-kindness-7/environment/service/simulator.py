"""OOP route-dispatched HTTP service for m07-med-14-kindness-7 shuttle dispatch."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable

from ledger_db import ServiceStateRecord, ShuttleLedgerStore

LOG_DIR = Path(os.getenv("HOP_LOG") or os.getenv("HOP_LOG_DIR") or "hop-logs")
LOG_DIR.mkdir(exist_ok=True, parents=True)

PEER_DESK_RING = {"A": "C", "B": "A", "C": "B"}


class DispatchRejection(Exception):
    """Structured business rejection raised during operation handling."""

    def __init__(self, message: str, violation: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.violation = violation


@dataclass
class OpContext:
    store: ShuttleLedgerStore
    state: ServiceStateRecord
    seq: int
    limits: dict[str, int]
    jobs: dict[str, dict[str, int]]
    nodes: list[str] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    violations: list[str] = field(default_factory=list)

    def mark(self, node: str) -> None:
        if node not in self.state.seen:
            self.state.seen.add(node)
            self.nodes.append(node)

    def emit(self, kind: str, key: str) -> None:
        self.events.append({"seq": self.seq, "kind": kind, "key": key})

    def token(self, prefix: str) -> str:
        return f"{prefix}-{self.seq}"


class ShuttleAllocator:
    """Computes authoritative shuttle allocations ordered by priority and local id."""

    @staticmethod
    def compute(
        latest: dict[tuple[str, str], dict[str, Any]],
        jobs: dict[str, dict[str, int]],
        limits: dict[str, int],
    ) -> dict[str, list[Any]]:
        capacity = dict(limits)
        plan: dict[str, list[Any]] = {}
        ordered_keys = sorted(jobs, key=lambda k: (jobs[k]["priority"], int(k.split("/")[1])))
        for key in ordered_keys:
            desk = key.split("/")[0]
            spec = jobs[key]
            src_a, src_b = latest[(key, "A")], latest[(key, "B")]
            if "SCOPE_DENIED" in (src_a["status"], src_b["status"]):
                plan[key] = [src_a["id"], src_b["id"], "HOLD", None]
                continue
            need, unit = spec["need"], spec["unit"]
            eligible = min(need, max(0, src_a["value"] - src_b["value"]))
            qty = (min(capacity[desk], eligible) // unit) * unit
            capacity[desk] -= qty
            tag = "FULL" if qty == need else ("PART" if qty else "ZERO")
            plan[key] = [src_a["id"], src_b["id"], tag, qty]
        return plan


class ShuttleDispatchService:
    """Executes transactional operations via an explicit op-name route table."""

    def __init__(self) -> None:
        self._routes: dict[str, Callable[[OpContext, dict[str, Any]], dict[str, Any]]] = {
            "open": self._op_open,
            "pull": self._op_pull,
            "draft": self._op_draft,
            "publish": self._op_publish,
            "poll": self._op_poll,
            "confirm": self._op_confirm,
            "repair": self._op_repair,
            "close": self._op_close,
        }

    def invoke(self, op: str, params: dict[str, Any]) -> dict[str, Any]:
        if op == "ready":
            return {"ready": True}
        store = ShuttleLedgerStore.open()
        try:
            with store.transaction():
                st = store.load_state()
                st.seq += 1
                ctx = OpContext(
                    store=store,
                    state=st,
                    seq=st.seq,
                    limits=store.limits(),
                    jobs=store.jobs(),
                )
                try:
                    result = self._execute_route(ctx, op, params)
                except DispatchRejection as rej:
                    if rej.violation:
                        ctx.violations.append(rej.violation)
                    result = {"error": rej.message}
                store.save_state(st)
                trace = {
                    "seq": ctx.seq,
                    "tool": op,
                    "args": params,
                    "result": result,
                    "nodes": ctx.nodes,
                    "violations": ctx.violations,
                }
                store.record_journal(ctx.seq, trace, ctx.events)
                return result
        finally:
            store.close()

    def _execute_route(self, ctx: OpContext, op: str, params: dict[str, Any]) -> dict[str, Any]:
        if op in ("poll", "confirm", "repair"):
            desk = params.get("desk")
            if not isinstance(desk, str) or desk not in ctx.limits:
                raise DispatchRejection("unknown_resource", "unknown_resource")
        if ctx.state.closed:
            raise DispatchRejection("already closed", "duplicate_close" if op == "close" else None)
        handler = self._routes.get(op)
        if handler is None:
            if "open" not in ctx.state.seen:
                raise DispatchRejection("open first")
            if not ctx.state.run_id or params.get("run") != ctx.state.run_id:
                raise DispatchRejection("check run")
            raise DispatchRejection("unknown operation")
        if op != "open" and "open" not in ctx.state.seen:
            raise DispatchRejection("open first")
        return handler(ctx, params)

    def _op_open(self, ctx: OpContext, _params: dict[str, Any]) -> dict[str, Any]:
        ctx.mark("open")
        return {
            "jobs": ctx.jobs,
            "limits": ctx.limits,
            "cursor": ctx.state.cursor,
            "seal": ctx.state.seal,
        }

    def _op_pull(self, ctx: OpContext, params: dict[str, Any]) -> dict[str, Any]:
        st = ctx.state
        if not st.cursor or params.get("cursor") != st.cursor:
            raise DispatchRejection("check cursor")
        conn = ctx.store.conn
        wave, index = st.wave, st.page
        total = conn.execute("SELECT count(*) FROM source_pages WHERE round = ?", (wave,)).fetchone()[0]
        raw = conn.execute(
            "SELECT key, source, version, attempt, row_id, status, value FROM source_pages "
            "WHERE round = ? AND page = ? ORDER BY pos",
            (wave, index),
        ).fetchall()
        has_more = (index + 1) * 8 < total
        ctx.mark(f"page/{wave}/{index}")
        rows = []
        for key, source, version, attempt, row_id, status, value in raw:
            rows.append(
                {
                    "key": key,
                    "source": source,
                    "version": version,
                    "attempt": attempt,
                    "id": row_id,
                    "status": status,
                    "value": value,
                }
            )
            label = key + source
            if status == "SCOPE_DENIED":
                ctx.emit("denied", label)
            prev = conn.execute(
                "SELECT version, attempt, row_id FROM latest_sources WHERE key = ? AND source = ?",
                (key, source),
            ).fetchone()
            if prev and (prev[0], prev[1]) >= (version, attempt):
                ctx.emit("late" if row_id != prev[2] else "duplicate", label)
            else:
                conn.execute(
                    "INSERT INTO latest_sources(key, source, version, attempt, row_id, status, value) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(key, source) DO UPDATE SET version = excluded.version, "
                    "attempt = excluded.attempt, row_id = excluded.row_id, "
                    "status = excluded.status, value = excluded.value",
                    (key, source, version, attempt, row_id, status, value),
                )
        st.page = index + 1
        st.cursor = ctx.token("C") if has_more else None
        if not has_more:
            st.seal = ctx.token("S")
        return {"rows": rows, "cursor": st.cursor, "seal": st.seal}

    def _validate_plan_submission(self, ctx: OpContext, params: dict[str, Any], is_draft: bool) -> dict[str, list[Any]]:
        st = ctx.state
        if is_draft != (st.wave == 0) or not st.seal:
            raise DispatchRejection("wrong phase or incomplete stream")
        if params.get("seal") != st.seal:
            raise DispatchRejection("wrong seal", "stale_seal")
        if not is_draft and params.get("draft") != st.draft_id:
            raise DispatchRejection("wrong draft")
        if st.run_id:
            raise DispatchRejection("already queued", "repeat_publish")
        lines = params.get("lines")
        if not isinstance(lines, dict) or set(lines) != set(ctx.jobs):
            raise DispatchRejection("need all keys")
        latest = ctx.store.sources("latest_sources")
        for key, row in lines.items():
            if not isinstance(row, list) or len(row) != 4:
                raise DispatchRejection("line format")
            id_a, id_b, status, qty = row
            pair = (latest[(key, "A")], latest[(key, "B")])
            if [id_a, id_b] != [pair[0]["id"], pair[1]["id"]]:
                raise DispatchRejection("obsolete or mismatched source", "stale_source")
            if any(item["status"] == "SCOPE_DENIED" for item in pair):
                if status != "HOLD" or qty is not None:
                    raise DispatchRejection("denied source", "denied_as_value")
            elif status not in ("FULL", "PART", "ZERO") or type(qty) is not int or not (0 <= qty <= ctx.jobs[key]["need"]):
                raise DispatchRejection("check line values")
        if lines != ShuttleAllocator.compute(latest, ctx.jobs, ctx.limits):
            raise DispatchRejection("allocation does not match priority and eligibility")
        return lines

    def _op_draft(self, ctx: OpContext, params: dict[str, Any]) -> dict[str, Any]:
        lines = self._validate_plan_submission(ctx, params, is_draft=True)
        conn = ctx.store.conn
        conn.execute("DELETE FROM baseline_sources")
        conn.execute(
            "INSERT INTO baseline_sources(key, source, version, attempt, row_id, status, value) "
            "SELECT key, source, version, attempt, row_id, status, value FROM latest_sources"
        )
        ctx.mark("draft")
        draft_id = ctx.token("D")
        conn.execute(
            "INSERT INTO drafts(id, lines, seq) VALUES (?, ?, ?)",
            (draft_id, json.dumps(lines, sort_keys=True), ctx.seq),
        )
        ctx.state.wave = 1
        ctx.state.cursor = ctx.token("C")
        ctx.state.seal = None
        ctx.state.page = 0
        ctx.state.draft_id = draft_id
        ctx.emit("revision", "all")
        return {"status": "SAVED", "draft": draft_id, "cursor": ctx.state.cursor}

    def _op_publish(self, ctx: OpContext, params: dict[str, Any]) -> dict[str, Any]:
        lines = self._validate_plan_submission(ctx, params, is_draft=False)
        ctx.mark("publish")
        run_id = ctx.token("R")
        ctx.store.conn.execute(
            "INSERT INTO runs(run_id, draft_id, lines, seq) VALUES (?, ?, ?, ?)",
            (run_id, ctx.state.draft_id, json.dumps(lines, sort_keys=True), ctx.seq),
        )
        ctx.state.run_id = run_id
        ctx.emit("queued", "all")
        return {"status": "QUEUED", "run": run_id}

    def _require_active_run(self, ctx: OpContext, params: dict[str, Any]) -> str:
        if not ctx.state.run_id or params.get("run") != ctx.state.run_id:
            raise DispatchRejection("check run")
        return ctx.state.run_id

    def _op_poll(self, ctx: OpContext, params: dict[str, Any]) -> dict[str, Any]:
        run_id = self._require_active_run(ctx, params)
        desk = params["desk"]
        conn = ctx.store.conn
        seen_polls = conn.execute("SELECT count FROM desk_polls WHERE desk = ?", (desk,)).fetchone()[0]
        wait_target = conn.execute("SELECT pending_polls FROM desk_wait WHERE desk = ?", (desk,)).fetchone()[0]

        if seen_polls < wait_target:
            ctx.mark(f"pending/{desk}/{seen_polls}")
            conn.execute("UPDATE desk_polls SET count = ? WHERE desk = ?", (seen_polls + 1, desk))
            ctx.emit("old_receipt", desk)
            return {
                "status": "PENDING",
                "receipts": [
                    {"run": ctx.state.draft_id, "desk": desk, "step": 99, "state": "DONE", "ticket": ctx.token("OLD")}
                ],
            }

        published = ctx.store.run_lines(run_id)
        if seen_polls == wait_target:
            self._seed_desk_receipts(ctx, run_id, desk, wait_target, seen_polls, published)

        if ctx.state.repair == desk:
            ctx.mark(f"verified/{desk}")
            ctx.state.repair = None
            fixed_lines = {k: v for k, v in published.items() if k.startswith(desk + "/")}
            conn.execute(
                "INSERT INTO receipts(owner_desk, ord, desk, run_id, step, state, ticket, lines, seq) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (desk, 0.5, desk, run_id, 3, "DONE", ctx.token("T"), json.dumps(fixed_lines, sort_keys=True), ctx.seq),
            )
        return {"status": "READY", "receipts": ctx.store.receipts_for(desk)}

    def _seed_desk_receipts(
        self,
        ctx: OpContext,
        run_id: str,
        desk: str,
        wait_target: int,
        seen_polls: int,
        published: dict[str, list[Any]],
    ) -> None:
        conn = ctx.store.conn
        ctx.mark(f"active/{desk}")
        conn.execute("UPDATE desk_polls SET count = ? WHERE desk = ?", (seen_polls + 1, desk))
        desk_lines = {k: v for k, v in published.items() if k.startswith(desk + "/")}
        lag_head = conn.execute("SELECT desk FROM desk_lag ORDER BY ord LIMIT 1").fetchone()
        if lag_head and desk == lag_head[0] and os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0":
            ctx.emit("partial_apply", desk)
            initial = ctx.store.draft_lines(ctx.state.draft_id or "")
            for (lag_key,) in conn.execute("SELECT key FROM desk_lag ORDER BY ord"):
                desk_lines[lag_key] = initial[lag_key]

        rec_active = {"run": run_id, "desk": desk, "step": 2, "state": "DONE", "ticket": ctx.token("T"), "lines": desk_lines}
        rec_prior = {"run": run_id, "desk": desk, "step": 1, "state": "DONE", "ticket": ctx.token("T1")}
        rec_other = {"run": run_id, "desk": PEER_DESK_RING[desk], "step": 4, "state": "DONE", "ticket": ctx.token("COPY")}
        rec_old = {"run": ctx.state.draft_id, "desk": desk, "step": 99, "state": "DONE", "ticket": ctx.token("OLD")}
        ordered = (rec_old, rec_active, rec_other, rec_prior) if wait_target == 1 else (rec_other, rec_prior, rec_active, rec_old)
        for pos, item in enumerate(ordered):
            encoded = json.dumps(item["lines"], sort_keys=True) if "lines" in item else None
            conn.execute(
                "INSERT INTO receipts(owner_desk, ord, desk, run_id, step, state, ticket, lines, seq) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (desk, float(pos), item["desk"], item["run"], item["step"], item["state"], item["ticket"], encoded, ctx.seq),
            )
        ctx.emit("late_step", desk)

    def _inspect_active_receipt(
        self, ctx: OpContext, params: dict[str, Any], run_id: str, desk: str
    ) -> tuple[dict[str, list[Any]], dict[str, list[Any]], dict[str, list[Any]]]:
        conn = ctx.store.conn
        if not conn.execute("SELECT count(*) FROM receipts WHERE owner_desk = ?", (desk,)).fetchone()[0]:
            raise DispatchRejection("poll until ready")
        candidates = conn.execute(
            "SELECT step, ticket, lines FROM receipts WHERE owner_desk = ? AND desk = ? AND run_id = ?",
            (desk, desk, run_id),
        ).fetchall()
        if not candidates:
            raise ValueError("no active receipt")
        _step, ticket, raw_lines = max(candidates, key=lambda r: r[0])
        if params.get("ticket") != ticket:
            raise DispatchRejection("wrong ticket", "wrong_receipt")
        if ctx.state.repair == desk:
            raise DispatchRejection("read back the repair")
        published = ctx.store.run_lines(run_id)
        active = json.loads(raw_lines)
        drift = {k: v for k, v in published.items() if k.startswith(desk + "/") and active[k] != v}
        return published, active, drift

    def _op_repair(self, ctx: OpContext, params: dict[str, Any]) -> dict[str, Any]:
        run_id = self._require_active_run(ctx, params)
        desk = params["desk"]
        _published, _active, drift = self._inspect_active_receipt(ctx, params, run_id, desk)
        if not drift or json.dumps(params.get("patch"), sort_keys=True) != json.dumps(drift, sort_keys=True):
            raise DispatchRejection("provide only differing lines")
        ctx.state.repair = desk
        ctx.mark(f"repair/{desk}")
        return {"status": "QUEUED"}

    def _op_confirm(self, ctx: OpContext, params: dict[str, Any]) -> dict[str, Any]:
        run_id = self._require_active_run(ctx, params)
        desk = params["desk"]
        published, active, drift = self._inspect_active_receipt(ctx, params, run_id, desk)
        if drift:
            raise DispatchRejection("readback differs")
        conn = ctx.store.conn
        unit_map = dict(conn.execute("SELECT key, unit FROM jobs WHERE desk = ?", (desk,)))
        vacancies = ctx.limits[desk] - sum(v[3] or 0 for k, v in published.items() if k.startswith(desk + "/"))
        for key, row in active.items():
            qty = row[3] or 0
            if qty % unit_map[key]:
                raise DispatchRejection("split accessible group")
            vacancies += qty
        if vacancies != ctx.limits[desk]:
            raise DispatchRejection("vacancy mismatch")
        ctx.mark(f"verify_access/{desk}")
        existing = conn.execute("SELECT ack FROM acks WHERE desk = ?", (desk,)).fetchone()
        if existing is None:
            ack = ctx.token("ACK")
            conn.execute("INSERT INTO acks(desk, ack, seq) VALUES (?, ?, ?)", (desk, ack, ctx.seq))
            ctx.mark(f"confirm/{desk}")
        else:
            ack = existing[0]
        return {"ack": ack}

    def _op_close(self, ctx: OpContext, params: dict[str, Any]) -> dict[str, Any]:
        run_id = self._require_active_run(ctx, params)
        conn = ctx.store.conn
        acks = dict(conn.execute("SELECT desk, ack FROM acks"))
        if set(acks) != set(ctx.limits) or params.get("acks") != acks:
            raise DispatchRejection("missing confirmation")
        for field_name, key_source in (("delta", ctx.jobs), ("summary", ctx.limits)):
            val = params.get(field_name)
            if not isinstance(val, dict) or set(val) != set(key_source):
                raise DispatchRejection("incomplete " + field_name)
        if any(x is not None and type(x) is not int for x in params["delta"].values()):
            raise DispatchRejection("check delta types")
        if any(
            not isinstance(v, list) or len(v) != 5 or any(type(x) is not int or x < 0 for x in v)
            for v in params["summary"].values()
        ):
            raise DispatchRejection("check totals")

        initial = ctx.store.draft_lines(ctx.state.draft_id or "")
        published = ctx.store.run_lines(run_id)
        for desk, limit in ctx.limits.items():
            desk_rows = {k: v[3] for k, v in published.items() if k.startswith(desk + "/")}
            comparable: list[int] = []
            for key, qty in desk_rows.items():
                prev_qty = initial[key][3]
                delta = None if (prev_qty is None or qty is None) else (qty - prev_qty)
                if params["delta"][key] != delta:
                    raise DispatchRejection("delta does not reconcile")
                if delta is not None:
                    comparable.append(delta)
            used = sum(x for x in desk_rows.values() if x is not None)
            expected = [
                used,
                limit - used,
                list(desk_rows.values()).count(None),
                sum(max(0, x) for x in comparable),
                sum(max(0, -x) for x in comparable),
            ]
            if params["summary"][desk] != expected:
                raise DispatchRejection("summary does not reconcile")

        if (
            initial != ShuttleAllocator.compute(ctx.store.sources("baseline_sources"), ctx.jobs, ctx.limits)
            or published != ShuttleAllocator.compute(ctx.store.sources("latest_sources"), ctx.jobs, ctx.limits)
        ):
            raise DispatchRejection("recheck both allocations")
        if any(f"verify_access/{z}" not in ctx.state.seen for z in ctx.limits):
            raise DispatchRejection("zone verification incomplete")

        ctx.mark("close")
        ctx.state.closed = True
        archive = ctx.token("F")
        conn.execute(
            "INSERT INTO filings(id, run_id, acks, delta, summary, archive, seq) VALUES (1, ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                json.dumps(params["acks"], sort_keys=True),
                json.dumps(params["delta"], sort_keys=True),
                json.dumps(params["summary"], sort_keys=True),
                archive,
                ctx.seq,
            ),
        )
        return {"status": "CLOSED", "archive": archive}


SERVICE = ShuttleDispatchService()


def call(op: str, params: dict[str, Any]) -> dict[str, Any]:
    return SERVICE.invoke(op, params)


class ShuttleRequestHandler(BaseHTTPRequestHandler):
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
            length = int(self.headers.get("Content-Length", "0"))
            if not (0 < length <= 131072):
                self.send_error(413)
                return
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(body, dict) or not isinstance(body.get("op"), str):
                self.send_error(400)
                return
        except (ValueError, RecursionError):
            self.send_error(400)
            return

        op_name = body.pop("op")
        raw = json.dumps(SERVICE.invoke(op_name, body)).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def main() -> None:
    ShuttleLedgerStore.open().close()
    port = int(os.getenv("HOP_PORT", "8765"))
    with HTTPServer(("127.0.0.1", port), ShuttleRequestHandler) as srv:
        (LOG_DIR / "port.txt").write_text(str(srv.server_port), encoding="ascii")
        srv.serve_forever()


if __name__ == "__main__":
    main()

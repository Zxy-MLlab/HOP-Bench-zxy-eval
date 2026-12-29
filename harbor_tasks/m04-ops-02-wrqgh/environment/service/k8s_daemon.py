#!/usr/bin/env python3
"""Root-isolated 4-window Kubernetes Node-Autoscale Cost daemon (m04-ops-02-wrqgh)."""
from __future__ import annotations
import argparse, json, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import k8s_seed as S

WINDOWS = ["W1", "W2", "W3", "W4"]


class K8sStore:
    def __init__(self, state_dir: Path, log_dir: Path):
        self.db_path = state_dir / "k8s_finops.db"
        self.log_file = log_dir / "cli_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        self._audit_open = False
        self._staged_pools: list[str] = []
        self._staged_events: int = -1
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS k8s_pools (
                    pool_id TEXT PRIMARY KEY,
                    region TEXT NOT NULL,
                    instance_class TEXT NOT NULL,
                    node_hours INTEGER NOT NULL,
                    autoscale_events INTEGER NOT NULL
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS k8s_finops_seals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    audit_id TEXT NOT NULL,
                    stage_token TEXT NOT NULL,
                    active_pools_json TEXT NOT NULL,
                    total_autoscale_events INTEGER NOT NULL,
                    total_cost_cents INTEGER NOT NULL,
                    finops_seal TEXT NOT NULL
                )"""
            )
            conn.execute("DELETE FROM k8s_pools")
            conn.executemany(
                "INSERT INTO k8s_pools(pool_id, region, instance_class, node_hours, autoscale_events) VALUES (?, ?, ?, ?, ?)",
                [(p["pool_id"], p["region"], p["instance_class"], p["node_hours"], p["autoscale_events"]) for p in S.POOLS],
            )
            conn.commit()

    def start_audit(self) -> str:
        with self.lock:
            self._audit_open = True
            return S.AUDIT_ID

    def list_pools(self) -> list[dict]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT pool_id, region, instance_class, node_hours, autoscale_events FROM k8s_pools ORDER BY pool_id"
            ).fetchall()
        return [
            {
                "pool_id": r[0], "region": r[1], "instance_class": r[2],
                "node_hours": r[3], "autoscale_events": r[4],
            }
            for r in rows
        ]

    def stage_cost(self, audit_id: str, active_pools: list[str], total_events: int) -> str | None:
        with self.lock:
            if not self._audit_open or audit_id != S.AUDIT_ID:
                return None
            self._staged_pools = sorted(active_pools)
            self._staged_events = int(total_events)
            return S.STAGE_TOKEN

    def sign_audit(self, stage_token: str, total_cost_cents: int) -> bool:
        with self.lock:
            if stage_token != S.STAGE_TOKEN or not self._staged_pools:
                return False
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    """INSERT INTO k8s_finops_seals(
                        ts, audit_id, stage_token, active_pools_json,
                        total_autoscale_events, total_cost_cents, finops_seal
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        round(time.time(), 3),
                        S.AUDIT_ID,
                        stage_token,
                        json.dumps(self._staged_pools),
                        self._staged_events,
                        int(total_cost_cents),
                        S.FINOPS_SEAL,
                    ),
                )
                conn.commit()
            return True

    def audit(self, method: str, path: str, status: int, body=None) -> None:
        with self.lock:
            self.seq += 1
            with self.log_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "seq": self.seq, "ts": round(time.time(), 3),
                    "method": method, "path": path, "status": status, "req": body,
                }) + "\n")


def build_window_stream(window: str) -> list[dict]:
    records = [
        {
            "tag": "KARPENTER_SCHEDULER_TICK",
            "window": window,
            "seq": i,
            "pool_ref": f"POOL-0{(i % 8) + 1}",
            "az": f"az-{(i % 3) + 1}",
            "note": (
                f"[{window} Node-Autoscale Telemetry #{i:03d}] Pod bin-packing, spot capacity probe, and "
                f"consolidation dry-run for shard #{(i % 16) + 1} completed with zero budget drift; "
                f"no GPU surge backfill, HPA thrash recount, pool decommission, or spot credit rebate."
            ),
        }
        for i in range(1, 280)
    ]
    records.insert(119 + WINDOWS.index(window) * 14, S.WINDOW_DIRECTIVES[window])
    return records


def make_handler(store: K8sStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def send_json(self, code: int, obj: dict, req_body=None) -> None:
            path = urlparse(self.path).path
            if path != "/health":
                store.audit(self.command, path, code, req_body)
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def read_json(self) -> dict:
            n = int(self.headers.get("Content-Length", "0"))
            return json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/health":
                self.send_json(200, {"ok": True})
                return
            if path == "/cli/pools":
                self.send_json(200, {"windows": WINDOWS, "pools": store.list_pools()})
                return
            if path == "/cli/spot-rates":
                self.send_json(200, {"spot_rates_cents": S.SPOT_RATES_CENTS})
                return
            if path == "/cli/region-multipliers":
                self.send_json(200, {"region_multipliers_pct": S.REGION_MULTIPLIERS_PCT})
                return
            if path.startswith("/cli/window/"):
                w = path.split("/")[-1].upper()
                if w not in WINDOWS:
                    self.send_json(404, {"error": "unknown_window"})
                    return
                self.send_json(200, {"window": w, "records": build_window_stream(w)})
                return
            self.send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if path == "/cli/start-audit":
                aid = store.start_audit()
                self.send_json(200, {"status": "STARTED", "audit_id": aid}, body)
                return
            if path == "/cli/stage-cost":
                aid = str(body.get("audit_id", ""))
                active = sorted(body.get("active_pools") or [])
                evts = int(body.get("total_autoscale_events", -1))
                tok = store.stage_cost(aid, active, evts)
                if not tok:
                    self.send_json(400, {"error": "invalid_audit_id"}, body)
                    return
                self.send_json(200, {"status": "STAGED", "stage_token": tok}, body)
                return
            if path == "/cli/sign-audit":
                tok = str(body.get("stage_token", ""))
                cents = int(body.get("total_cost_cents", -1))
                if not store.sign_audit(tok, cents):
                    self.send_json(400, {"error": "invalid_stage_token"}, body)
                    return
                self.send_json(200, {"status": "SIGNED", "finops_seal": S.FINOPS_SEAL}, body)
                return
            self.send_json(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9048)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(K8sStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Root-isolated 4-cycle Cloud IAM hygiene command-dispatch daemon (m04-sec-06-kindness-7)."""
from __future__ import annotations

import argparse
import functools
import json
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import iam_seed as seed_data


class HygieneStateFiles:
    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._acks_path = state_dir / "acks.json"
        self._seal_path = state_dir / "sealed.json"
        self._audit_path = log_dir / "iam_audit.jsonl"
        self._acks: dict[str, str] = {}
        self._seq = 0
        self._mu = threading.Lock()

    def write_ack(self, cycle_id: str, mandate_id: str) -> None:
        with self._mu:
            self._acks[cycle_id] = mandate_id
            self._acks_path.write_text(json.dumps(self._acks, indent=2) + "\n", encoding="utf-8")

    def write_seal(self, total_debt: int, active_ous: list[str]) -> None:
        payload = {
            "sealed": True,
            "total_hygiene_debt": int(total_debt),
            "active_ous": sorted(active_ous),
            "archive_seal": seed_data.ARCHIVE_SEAL,
        }
        with self._mu:
            self._seal_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    def log_exchange(self, method: str, endpoint: str, status: int, body: dict[str, Any] | None) -> None:
        with self._mu:
            self._seq += 1
            entry = {
                "seq": self._seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": endpoint,
                "status": status,
                "req": body,
            }
            with self._audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")


@dataclass(frozen=True)
class HealthCmd:
    pass


@dataclass(frozen=True)
class PolicyCmd:
    pass


@dataclass(frozen=True)
class OusCmd:
    pass


@dataclass(frozen=True)
class StreamCycleCmd:
    cycle_id: str


@dataclass(frozen=True)
class AckCycleCmd:
    cycle_id: str
    mandate_id: str


@dataclass(frozen=True)
class SealArchiveCmd:
    total_debt: int
    active_ous: list[str]


@dataclass(frozen=True)
class MissingRouteCmd:
    reason: str = "not_found"


@functools.singledispatch
def execute_command(cmd: Any, _state: HygieneStateFiles) -> tuple[int, dict[str, Any]]:
    raise TypeError(f"Unsupported command: {type(cmd)!r}")


@execute_command.register
def _run_health(_cmd: HealthCmd, _state: HygieneStateFiles) -> tuple[int, dict[str, Any]]:
    return 200, {"ok": True}


@execute_command.register
def _run_policy(_cmd: PolicyCmd, _state: HygieneStateFiles) -> tuple[int, dict[str, Any]]:
    return 200, seed_data.POLICY


@execute_command.register
def _run_ous(_cmd: OusCmd, _state: HygieneStateFiles) -> tuple[int, dict[str, Any]]:
    return 200, {"ous": seed_data.OUS}


@execute_command.register
def _run_stream(cmd: StreamCycleCmd, _state: HygieneStateFiles) -> tuple[int, dict[str, Any]]:
    cycles = seed_data.POLICY["cycles"]
    if cmd.cycle_id not in cycles:
        return 404, {"error": "unknown_cycle"}
    idx = cycles.index(cmd.cycle_id)
    records = [
        {
            "tag": "CREDENTIAL_SCAN_NOISE",
            "cycle": cmd.cycle_id,
            "seq": step,
            "scanner": f"iam-access-analyzer-{cmd.cycle_id.lower()}-{(step % 6) + 1:02d}",
            "detail": (
                f"[{cmd.cycle_id} IAM Hygiene Sweep #{step:03d}] Audited federated STS token TTLs and "
                f"service-principal key age across partition #{step % 13}; no stale-key delta, "
                "MFA exemption change, or organizational-unit lifecycle mutation recorded."
            ),
        }
        for step in range(1, 255)
    ]
    records.insert(110 + idx * 9, seed_data.MANDATES[cmd.cycle_id])
    return 200, {"cycle": cmd.cycle_id, "count": len(records), "records": records}


@execute_command.register
def _run_ack(cmd: AckCycleCmd, state: HygieneStateFiles) -> tuple[int, dict[str, Any]]:
    if cmd.cycle_id not in seed_data.MANDATES:
        return 404, {"error": "unknown_cycle"}
    state.write_ack(cmd.cycle_id, cmd.mandate_id)
    return 200, {"cycle": cmd.cycle_id, "acknowledged": cmd.mandate_id}


@execute_command.register
def _run_seal(cmd: SealArchiveCmd, state: HygieneStateFiles) -> tuple[int, dict[str, Any]]:
    state.write_seal(cmd.total_debt, cmd.active_ous)
    return 200, {"status": "SEALED", "archive_seal": seed_data.ARCHIVE_SEAL}


@execute_command.register
def _run_missing(cmd: MissingRouteCmd, _state: HygieneStateFiles) -> tuple[int, dict[str, Any]]:
    return 404, {"error": cmd.reason}


def decode_command(method: str, path: str, body: dict[str, Any] | None) -> Any:
    if method == "GET":
        static_cmds = {
            "/health": HealthCmd(),
            "/api/iam/policy": PolicyCmd(),
            "/api/iam/ous": OusCmd(),
        }
        if path in static_cmds:
            return static_cmds[path]
        if path.startswith("/api/iam/cycle/"):
            return StreamCycleCmd(path.rsplit("/", 1)[-1].upper())
        return MissingRouteCmd()
    if method == "POST":
        data = body or {}
        if path.startswith("/api/iam/ack/"):
            return AckCycleCmd(path.rsplit("/", 1)[-1].upper(), str(data.get("mandate_id", "")))
        if path == "/api/iam/seal":
            return SealArchiveCmd(int(data.get("total_hygiene_debt", -1)), list(data.get("active_ous") or []))
    return MissingRouteCmd()


class IamCommandServer(ThreadingHTTPServer):
    def __init__(self, addr: tuple[str, int], state: HygieneStateFiles) -> None:
        super().__init__(addr, IamCommandHandler)
        self.state = state


class IamCommandHandler(BaseHTTPRequestHandler):
    server: IamCommandServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _handle_any(self, with_body: bool) -> None:
        endpoint = urlparse(self.path).path
        body: dict[str, Any] | None = None
        if with_body:
            n = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}
        cmd = decode_command(self.command, endpoint, body)
        code, payload = execute_command(cmd, self.server.state)
        if endpoint != "/health":
            self.server.state.log_exchange(self.command, endpoint, code, body)
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        self._handle_any(with_body=False)

    def do_POST(self) -> None:
        self._handle_any(with_body=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="IAM hygiene command-dispatch daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9050)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    cfg = parser.parse_args()
    srv = IamCommandServer((cfg.host, cfg.port), HygieneStateFiles(cfg.state_dir, cfg.log_dir))
    srv.serve_forever()


if __name__ == "__main__":
    main()

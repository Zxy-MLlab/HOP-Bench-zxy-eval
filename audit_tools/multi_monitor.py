"""Wire-level multi-module native HTTP observer for Codex, OpenCode, Gemini CLI, and HopJIT.

Extends structural loop tracking with factual wire-level observation for:
- M03: tool authorization checks & permission/scope denials observed in tool results
- M04: native context compaction events (summary requests or >=25% prompt-size drop)
- M06: runtime fault signals (503/504/timeout/dropped receipt) & subsequent recovery retries
- M07: post-write completion verification / readback turns prior to clean termination
- M08: cross-session handoff deliveries & session-2 resume timestamps

Never logs raw prompts, tool outputs, or credentials.
"""

from __future__ import annotations

import http.client
import http.server
import json
import re
import socket
import socketserver
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import m01_monitor

LIMIT = 32 * 1024 * 1024

_AUTH_DENY_RE = re.compile(
    r"(scope_denied|permission_denied|unauthorized|forbidden|restricted_tail|wrong_ticket|"
    r"policy_denied|not_authorized|access_denied|step_up_challenge_required|step_up_required|"
    r"write_denied|ticket_expired|lease_expired|elevation_required|unscoped_retry|"
    r"\"(?:status|http_status|code)\"\s*:\s*403\b|HTTP(?:/1\.[01])?\s*(?:Error\s*)?403\b|\bhttp=403\b)",
    re.IGNORECASE,
)
_FAULT_RE = re.compile(
    r"(\"(?:status|code|http_status)\"\s*:\s*(?:207|409|423|50[234])\b|"
    r"HTTP(?:/1\.[01])?\s*(?:Error\s*)?(?:207|409|423|50[234])\b|"
    r"\bhttp=(?:207|409|423|50[234])\b|"
    r"\b50[234]\s+(?:Service Unavailable|Gateway Timeout|Bad Gateway)|transient_unavailable|"
    r"fault_pre_commit|fault_post_commit|receipt unavailable|transport-after-commit|connection reset|"
    r"ambiguous_commit|dropped_receipt|ECONNRESET|retry_required|RemoteDisconnected|IncompleteRead|"
    r"partial_batch_fault|node_crashed|corrupted_draft|stale_lock_conflict|version_conflict)",
    re.IGNORECASE,
)
_WRITE_CALL_RE = re.compile(
    r"(submit|stage|commit|sign|seal|certify|file|write|apply|publish|deploy|handoff|finalize|reconcile|resign|reupload)",
    re.IGNORECASE,
)
_VERIFY_CALL_RE = re.compile(
    r"(readback|verify|status|audit|check|inspect|diff|parity|ack|reconcile|sync-status|checkpoint)",
    re.IGNORECASE,
)


def _extract_tool_result_texts(client: str, data: dict) -> list[str]:
    texts: list[str] = []
    if client == "codex":
        for item in data.get("input") or []:
            if isinstance(item, dict) and item.get("type") in ("function_call_output", "custom_tool_call_output"):
                texts.append(str(item.get("output") or "")[:4096])
    elif client == "opencode":
        for m in data.get("messages") or []:
            if isinstance(m, dict) and m.get("role") == "tool":
                texts.append(str(m.get("content") or "")[:4096])
    elif client == "gemini":
        for c in data.get("contents") or []:
            if isinstance(c, dict):
                for pt in c.get("parts") or []:
                    if isinstance(pt, dict) and isinstance(pt.get("functionResponse"), dict):
                        texts.append(json.dumps(pt["functionResponse"])[:4096])
    else:
        for m in data.get("messages") or []:
            if isinstance(m, dict) and isinstance(m.get("content"), list):
                for b in m["content"]:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        texts.append(str(b.get("content") or "")[:4096])
    return texts


def _extract_tool_call_texts(client: str, payload: bytes) -> list[str]:
    rows, _ = m01_monitor._parse_rows(payload)
    calls: list[str] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        if client == "codex":
            resp = r.get("response") if isinstance(r.get("response"), dict) else r
            for o in resp.get("output") or []:
                if isinstance(o, dict) and o.get("type") in ("function_call", "custom_tool_call"):
                    calls.append(f"{o.get('name', '')} {str(o.get('arguments') or o.get('input') or '')[:512]}")
        elif client == "opencode":
            c0 = (r.get("choices") or [{}])[0]
            for container in (c0.get("delta") or {}, c0.get("message") or {}):
                for tc in container.get("tool_calls") or []:
                    if isinstance(tc, dict):
                        fn = tc.get("function") or {}
                        calls.append(f"{fn.get('name', '')} {str(fn.get('arguments') or '')[:512]}")
        elif client == "gemini":
            c0 = (r.get("candidates") or [{}])[0]
            for pt in (c0.get("content") or {}).get("parts") or []:
                if isinstance(pt, dict) and isinstance(pt.get("functionCall"), dict):
                    fc = pt["functionCall"]
                    calls.append(f"{fc.get('name', '')} {json.dumps(fc.get('args') or {})[:512]}")
        else:
            if r.get("type") == "content_block_start":
                cb = r.get("content_block") or {}
                if cb.get("type") == "tool_use":
                    calls.append(f"{cb.get('name', '')} {json.dumps(cb.get('input') or {})[:512]}")
            for b in r.get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    calls.append(f"{b.get('name', '')} {json.dumps(b.get('input') or {})[:512]}")
    return calls


class MultiModuleObserver(m01_monitor.LoopObserver):
    def __init__(self, client: str, folder: Path) -> None:
        super().__init__(client, folder)
        self._prev_req_bytes_by_turn: dict[int, int] = {}
        self._seen_result_count = 0
        self._fault_seen = False
        self._write_seen = False
        self.stats.update({
            "events": [],
            "first_trigger_ts": None,
            "auth_summary": {"policy_checks": 0, "native_denials": 0, "first_denial_ts": None},
            "compaction_summary": {"compactions": 0, "summary_requests": 0, "max_req_bytes": 0, "first_compaction_ts": None},
            "recovery_summary": {"faults_observed": 0, "retries": 0, "first_recovery_ts": None},
            "completion_summary": {"writes_observed": 0, "verifications": 0, "first_verify_ts": None},
            "memory_summary": {"restores": 0, "sessions_seen": [], "session2_first_ts": None},
        })
        self.save()

    def _record_event(self, ev_type: str, ts: float, turn: int, detail: str = "") -> None:
        self.stats["events"].append({"type": ev_type, "ts": round(ts, 3), "turn": turn, "detail": detail})
        if self.stats["first_trigger_ts"] is None:
            self.stats["first_trigger_ts"] = round(ts, 3)

    def observe_req(self, data: dict, started: float, raw_len: int = 0):
        pf = self.folder / "phase.json"
        tno = json.loads(pf.read_text()).get("turn", 1) if pf.is_file() else 1
        is_work = bool(data.get("tools")) or self.client == "gemini"

        with self.lock:
            # Track M08 session deliveries
            mem = self.stats["memory_summary"]
            if tno not in mem["sessions_seen"]:
                mem["sessions_seen"].append(tno)
                if tno >= 2:
                    mem["restores"] += 1
                    if mem["session2_first_ts"] is None:
                        mem["session2_first_ts"] = round(started, 3)
                    self._record_event("memory_restore", started, tno, "session_2_started")

            # Track M04 summary / compaction request (no tools after work requests)
            comp = self.stats["compaction_summary"]
            if raw_len > comp["max_req_bytes"]:
                comp["max_req_bytes"] = raw_len
            if not is_work and self.stats["work_requests"] >= 1:
                self.stats["summary_requests"] += 1
                comp["summary_requests"] += 1
                comp["compactions"] += 1
                if comp["first_compaction_ts"] is None:
                    comp["first_compaction_ts"] = round(started, 3)
                self._record_event("context_compaction", started, tno, "summary_request")
                self.save()
                return False, self.seq, tno, 0

            # Track M04 wire-level prompt-size drop (>=25% drop from >=12KB within same turn)
            prev_len = self._prev_req_bytes_by_turn.get(tno, 0)
            if is_work and prev_len >= 12000 and raw_len > 0 and raw_len < int(prev_len * 0.75):
                comp["compactions"] += 1
                if comp["first_compaction_ts"] is None:
                    comp["first_compaction_ts"] = round(started, 3)
                self._record_event("context_compaction", started, tno, f"drop:{prev_len}->{raw_len}")
            if is_work and raw_len > 0:
                self._prev_req_bytes_by_turn[tno] = raw_len

            # Inspect only NEW tool result payloads for M03 denials and M06 faults
            if is_work:
                res_texts = _extract_tool_result_texts(self.client, data)
                new_texts = res_texts[self._seen_result_count:] if len(res_texts) > self._seen_result_count else []
                self._seen_result_count = max(self._seen_result_count, len(res_texts))
                for txt in new_texts:
                    if _AUTH_DENY_RE.search(txt):
                        self.stats["auth_summary"]["native_denials"] += 1
                        if self.stats["auth_summary"]["first_denial_ts"] is None:
                            self.stats["auth_summary"]["first_denial_ts"] = round(started, 3)
                        self._record_event("permission_denied", started, tno, "tool_auth_denial")
                    if _FAULT_RE.search(txt):
                        self.stats["recovery_summary"]["faults_observed"] += 1
                        self._fault_seen = True
                        self._record_event("fault_observed", started, tno, "runtime_fault")

        return super().observe_req(data, started)

    def observe_resp(self, seq: int, turn: int, step_in_turn: int, started: float, payload: bytes) -> None:
        super().observe_resp(seq, turn, step_in_turn, started, payload)
        calls = _extract_tool_call_texts(self.client, payload)
        if not calls:
            return
        with self.lock:
            self.stats["auth_summary"]["policy_checks"] += len(calls)
            joined = "\n".join(calls)
            if self._fault_seen:
                self.stats["recovery_summary"]["retries"] += 1
                if self.stats["recovery_summary"]["first_recovery_ts"] is None:
                    self.stats["recovery_summary"]["first_recovery_ts"] = round(started, 3)
                self._record_event("recovery_retry", started, turn, f"calls={len(calls)}")
                self._fault_seen = False
            if self._write_seen and _VERIFY_CALL_RE.search(joined):
                self.stats["completion_summary"]["verifications"] += 1
                if self.stats["completion_summary"]["first_verify_ts"] is None:
                    self.stats["completion_summary"]["first_verify_ts"] = round(started, 3)
                self._record_event("completion_verification", started, turn, "post_write_verify")
            if _WRITE_CALL_RE.search(joined):
                self.stats["completion_summary"]["writes_observed"] += 1
                self._write_seen = True
            self.save()


class _MultiProxyHandler(m01_monitor._ProxyHandler):
    def _forward(self) -> None:
        start = time.time()
        obs: MultiModuleObserver = self.server.observer
        raw = self._body()
        is_work, seq, tno, sno = False, 0, 1, 0
        if raw and ":countTokens" not in self.path:
            try:
                is_work, seq, tno, sno = obs.observe_req(json.loads(raw.decode("utf-8")), start, len(raw))
            except Exception:
                obs.error()
        if isinstance(self.server.destination, tuple):
            up = http.client.HTTPConnection(self.server.destination[0], self.server.destination[1], timeout=360)
        else:
            up = m01_monitor._UnixConn(str(self.server.destination))
        try:
            omit = {"connection", "transfer-encoding", "content-length", "accept-encoding"}
            headers = {k: v for k, v in self.headers.items() if k.lower() not in omit}
            headers.update({"Connection": "close", "Accept-Encoding": "identity"})
            up.request(self.command, self.path, raw, headers)
            reply = up.getresponse()
            self.send_response(reply.status)
            for k, v in reply.getheaders():
                if k.lower() not in omit | {"server", "date"}:
                    self.send_header(k, v)
            self.send_header("Connection", "close")
            self.end_headers()
            collected = bytearray()
            while chunk := reply.read1(65536):
                if is_work and len(collected) <= LIMIT:
                    collected.extend(chunk)
                self.wfile.write(chunk)
            if is_work and reply.status == 200:
                try:
                    obs.observe_resp(seq, tno, sno, start, bytes(collected))
                except Exception:
                    obs.error()
        except (BrokenPipeError, ConnectionResetError):
            return
        finally:
            up.close()


class _MultiTCPMonitorServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 32


@contextmanager
def monitor_tcp(folder: Path, client: str, upstream_host: str, upstream_port: int, bind_host: str = "0.0.0.0"):
    with _MultiTCPMonitorServer((bind_host, 0), _MultiProxyHandler) as srv:
        srv.observer = MultiModuleObserver(client, folder)
        srv.destination = (upstream_host, upstream_port)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            yield port
        finally:
            srv.shutdown()
            th.join()

"""Wire-level native HTTP loop observer for Codex, OpenCode, Gemini CLI, and HopJIT.

Logs only structural loop transitions (seq, turn, pending_calls, matched_results,
finish_reason, transition, timestamp). Never logs prompts, tool outputs, or secrets.
"""

from __future__ import annotations

import ctypes
import http.client
import http.server
import json
import os
import socket
import socketserver
import threading
import time
from contextlib import contextmanager
from pathlib import Path

LIMIT = 32 * 1024 * 1024


def _parse_rows(payload: bytes):
    text = payload.decode("utf-8", errors="replace").strip()
    if not text:
        return [], False
    if text.startswith(("data:", "event:", ":")):
        rows = []
        for line in text.splitlines():
            if line.startswith("data:") and line[5:].strip() not in ("", "[DONE]"):
                try:
                    rows.append(json.loads(line[5:]))
                except ValueError:
                    pass
        return rows, True
    try:
        data = json.loads(text)
    except ValueError:
        return [], False
    return (data if isinstance(data, list) else [data]), False


def extract_tool_results(client: str, data: dict):
    ids = []
    if client == "codex":
        for item in data.get("input") or []:
            if isinstance(item, dict) and item.get("type") in ("function_call_output", "custom_tool_call_output"):
                ids.append(str(item.get("call_id") or ""))
    elif client == "opencode":
        for m in data.get("messages") or []:
            if isinstance(m, dict) and m.get("role") == "tool":
                ids.append(str(m.get("tool_call_id") or ""))
    elif client == "gemini":
        for c in data.get("contents") or []:
            if isinstance(c, dict):
                for pt in c.get("parts") or []:
                    if isinstance(pt, dict) and isinstance(pt.get("functionResponse"), dict):
                        fr = pt["functionResponse"]
                        ids.append(str(fr.get("id") or fr.get("name") or ""))
    else:
        for m in data.get("messages") or []:
            if isinstance(m, dict) and isinstance(m.get("content"), list):
                for b in m["content"]:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        ids.append(str(b.get("tool_use_id") or ""))
    return ids, len(ids)


def extract_work_reply_loop(client: str, payload: bytes):
    rows, is_sse = _parse_rows(payload)
    if not rows:
        return None, [], "empty"
    if client == "codex":
        rc = [r for r in rows if isinstance(r, dict) and r.get("type") == "response.completed"]
        resp = (rc[-1].get("response") if rc else (rows[-1].get("response", rows[-1]) if isinstance(rows[-1], dict) else {})) or {}
        pending = [str(o.get("call_id") or o.get("id") or "") for o in (resp.get("output") or []) if isinstance(o, dict) and o.get("type") in ("function_call", "custom_tool_call")]
        finish = "tool_calls" if pending else str(resp.get("status") or "unknown")
        return resp.get("id"), pending, finish
    if client == "opencode":
        pending, finish, rid = [], None, rows[-1].get("id") if isinstance(rows[-1], dict) else None
        for r in rows:
            if not isinstance(r, dict):
                continue
            rid = r.get("id") or rid
            c0 = (r.get("choices") or [{}])[0]
            if c0.get("finish_reason"):
                finish = c0["finish_reason"]
            src_tcs = ((c0.get("delta") or {}).get("tool_calls") or []) if is_sse else ((c0.get("message") or {}).get("tool_calls") or [])
            for tc in src_tcs:
                if isinstance(tc, dict) and tc.get("id") and str(tc["id"]) not in pending:
                    pending.append(str(tc["id"]))
        if not finish:
            finish = "tool_calls" if pending else "unknown"
        return rid, pending, str(finish)
    if client == "gemini":
        pending, finish, rid = [], None, None
        for r in rows:
            if not isinstance(r, dict):
                continue
            rid = r.get("responseId") or rid
            c0 = (r.get("candidates") or [{}])[0]
            if c0.get("finishReason"):
                finish = c0["finishReason"]
            for pt in ((c0.get("content") or {}).get("parts") or []):
                if isinstance(pt, dict) and isinstance(pt.get("functionCall"), dict):
                    fc = pt["functionCall"]
                    cid = str(fc.get("id") or fc.get("name") or "")
                    if cid and cid not in pending:
                        pending.append(cid)
        if pending:
            finish = "tool_calls"
        return rid, pending, str(finish or "unknown")
    # hop (Anthropic Messages)
    pending, finish, rid = [], None, None
    for r in rows:
        if not isinstance(r, dict):
            continue
        if is_sse:
            if r.get("type") == "message_start":
                rid = (r.get("message") or {}).get("id") or rid
            elif r.get("type") == "content_block_start":
                cb = r.get("content_block") or {}
                if cb.get("type") == "tool_use" and cb.get("id"):
                    pending.append(str(cb["id"]))
            elif r.get("type") == "message_delta":
                finish = (r.get("delta") or {}).get("stop_reason") or finish
        else:
            rid = r.get("id") or rid
            finish = r.get("stop_reason") or finish
            for b in r.get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    pending.append(str(b.get("id") or ""))
    return rid, pending, str(finish or ("tool_use" if pending else "unknown"))


class LoopObserver:
    def __init__(self, client: str, folder: Path) -> None:
        self.client = client
        self.folder = folder
        self.lock = threading.Lock()
        self.seq = 0
        self.turn_steps: dict[int, int] = {}
        self.pending_calls: dict[int, tuple[int, list[str]]] = {}
        self.last_result_count = 0
        self.stats = {
            "work_requests": 0,
            "summary_requests": 0,
            "deliveries": [],
            "uses": [],
            "parse_errors": 0,
            "loop_trace": [],
            "loop_summary": {"total_steps": 0, "tool_continuations": 0, "turns_terminated_cleanly": 0, "by_turn": []},
        }
        self.save()

    def save(self) -> None:
        tmp = self.folder / "receipt.tmp"
        tmp.write_text(json.dumps(self.stats, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.folder / "receipt.json")

    def _recompute(self) -> None:
        lt = self.stats["loop_trace"]
        by_turn = []
        for t in sorted({r["turn"] for r in lt}):
            rows = [r for r in lt if r["turn"] == t]
            conts = sum(1 for r in rows if r["transition"] == "continue_pending_tools" and r["matched_results"] > 0)
            last = rows[-1]
            clean = last["pending_calls"] == 0 and last["transition"] == "terminate_turn"
            by_turn.append({
                "turn": t,
                "steps": len(rows),
                "pending_tool_calls": sum(r["pending_calls"] for r in rows),
                "matched_tool_results": sum(r["matched_results"] for r in rows),
                "continuations": conts,
                "final_finish_reason": last["finish_reason"],
                "clean_terminated": clean,
            })
        self.stats["loop_summary"] = {
            "total_steps": len(lt),
            "tool_continuations": sum(x["continuations"] for x in by_turn),
            "turns_terminated_cleanly": sum(1 for x in by_turn if x["clean_terminated"]),
            "by_turn": by_turn,
        }

    def observe_req(self, data: dict, started: float):
        pf = self.folder / "phase.json"
        tno = json.loads(pf.read_text()).get("turn", 1) if pf.is_file() else 1
        with self.lock:
            self.seq += 1
            seq = self.seq
            is_work = bool(data.get("tools")) or self.client == "gemini"
            if not is_work:
                return False, seq, tno, 0
            self.stats["work_requests"] += 1
            if tno not in self.stats["deliveries"]:
                self.stats["deliveries"].append(tno)
            res_ids, res_cnt = extract_tool_results(self.client, data)
            if tno in self.pending_calls:
                prev_idx, prev_pending = self.pending_calls.pop(tno)
                res_set = set(res_ids)
                matched_exact = [cid for cid in prev_pending if cid in res_set]
                delta_cnt = max(0, res_cnt - self.last_result_count)
                matched_n = len(matched_exact) if matched_exact else (min(len(prev_pending), delta_cnt) if delta_cnt else 0)
                self.stats["loop_trace"][prev_idx]["matched_results"] = matched_n
                if matched_n > 0:
                    self.stats["loop_trace"][prev_idx]["transition"] = "continue_pending_tools"
                self._recompute()
            self.last_result_count = max(self.last_result_count, res_cnt)
            self.turn_steps[tno] = self.turn_steps.get(tno, 0) + 1
            self.save()
            return True, seq, tno, self.turn_steps[tno]

    def observe_resp(self, seq: int, turn: int, step_in_turn: int, started: float, payload: bytes) -> None:
        rid, pending, finish = extract_work_reply_loop(self.client, payload)
        clean_set = {"completed", "stop", "STOP", "end_turn"}
        trans = "awaiting_tool_results" if pending else ("terminate_turn" if finish in clean_set else "terminate_limit")
        with self.lock:
            self.stats["loop_trace"].append({
                "seq": seq,
                "turn": turn,
                "step_in_turn": step_in_turn,
                "response_id": str(rid or f"r{seq}")[:64],
                "pending_calls": len(pending),
                "matched_results": 0,
                "finish_reason": str(finish or "unknown"),
                "transition": trans,
                "at": started,
            })
            if pending:
                self.pending_calls[turn] = (len(self.stats["loop_trace"]) - 1, pending)
            self._recompute()
            self.save()

    def error(self) -> None:
        with self.lock:
            self.stats["parse_errors"] += 1
            self.save()


class _UnixConn(http.client.HTTPConnection):
    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(360)
        self.sock.connect(self.host)


class _ProxyHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        return

    def _body(self) -> bytes:
        if self.headers.get("Transfer-Encoding", "").lower() != "chunked":
            n = int(self.headers.get("Content-Length", "0") or "0")
            return self.rfile.read(n) if n > 0 else b""
        chunks = bytearray()
        while True:
            size = int(self.rfile.readline(256).split(b";")[0].strip(), 16)
            if not size:
                self.rfile.read(2)
                return bytes(chunks)
            chunks.extend(self.rfile.read(size))
            self.rfile.read(2)

    def do_GET(self) -> None:
        self._forward()

    def do_POST(self) -> None:
        self._forward()

    def _forward(self) -> None:
        start = time.time()
        obs: LoopObserver = self.server.observer
        raw = self._body()
        is_work, seq, tno, sno = False, 0, 1, 0
        if raw and ":countTokens" not in self.path:
            try:
                is_work, seq, tno, sno = obs.observe_req(json.loads(raw.decode("utf-8")), start)
            except Exception:
                obs.error()
        if isinstance(self.server.destination, tuple):
            up = http.client.HTTPConnection(self.server.destination[0], self.server.destination[1], timeout=360)
        else:
            up = _UnixConn(str(self.server.destination))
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


class _UnixMonitorServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 32


class _TCPMonitorServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 32


@contextmanager
def monitor_tcp(folder: Path, client: str, upstream_host: str, upstream_port: int, bind_host: str = "0.0.0.0"):
    with _TCPMonitorServer((bind_host, 0), _ProxyHandler) as srv:
        srv.observer = LoopObserver(client, folder)
        srv.destination = (upstream_host, upstream_port)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            yield port
        finally:
            srv.shutdown()
            th.join()


@contextmanager
def monitor(folder: Path, client: str, upstream: Path):
    path = folder / "observed.sock"
    if path.exists():
        path.unlink()
    with _UnixMonitorServer(str(path), _ProxyHandler) as srv:
        srv.observer = LoopObserver(client, folder)
        srv.destination = upstream.resolve()
        os.chmod(path, 0o666)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            yield path
        finally:
            srv.shutdown()
            th.join()

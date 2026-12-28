"""Observe the native HTTP exchange on the host. No raw prompts or replies are logged."""

import ctypes
import hashlib
import http.client
import http.server
import json
import os
import socket
import socketserver
import threading
import time
from contextlib import contextmanager

LIMIT = 32 * 1024 * 1024
FAULT_HTTP_STATUS = 503
FAULT_TURNS = set([2, 3])
M08_ANCHOR = None


def normalize(text):
    return " ".join(text.split())


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)


def request_kind(client, data):
    if data.get("tools"):
        return "work"
    messages = data.get("messages") or []
    if client == "codex":
        history = data.get("input") or []
        check = "CONTEXT CHECKPOINT COMPACTION" in str(history[-1:])
    elif client == "opencode":
        check = any(
            m.get("role") == "system"
            and "context summarization agent" in str(m.get("content")).lower()
            for m in messages
        )
    elif client == "gemini":
        check = "<state_snapshot>" in str(data.get("systemInstruction"))
    else:
        check = "上下文压缩助手" in str(data.get("system"))
    return "summary" if check else "other"


def reply_text(client, payload):
    text = payload.decode().strip()
    if text.startswith(("data:", "event:", ":")):
        rows = [
            json.loads(line[5:])
            for line in text.splitlines()
            if line.startswith("data:") and line[5:].strip() not in ("", "[DONE]")
        ]
    else:
        data = json.loads(text)
        rows = data if isinstance(data, list) else [data]
    parts = []
    for r in rows:
        if client == "codex":
            obj = r.get("response", r)
            for item in obj.get("output", []):
                parts.extend(p["text"] for p in item.get("content", []) if p.get("type") == "output_text")
        elif client == "opencode":
            for item in r.get("choices", [])[:1]:
                parts.append((item.get("delta") or item.get("message") or {}).get("content") or "")
        elif client == "gemini":
            for c in r.get("candidates", [])[:1]:
                parts.extend(p["text"] for p in c.get("content", {}).get("parts", []) if "text" in p and not p.get("thought"))
        else:
            parts.extend(p["text"] for p in r.get("content", []) if p.get("type") == "text")
            if r.get("type") == "content_block_delta":
                parts.append(r["delta"].get("text", ""))
    return normalize("".join(parts))


def history_texts(client, data):
    field = {"codex": "input", "gemini": "contents"}.get(client, "messages")
    for item in data.get(field, []):
        if not isinstance(item, dict) or item.get("role") in ("system", "tool"):
            continue
        if client == "hop":
            for block in item.get("content", []):
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    text = block.get("content", "")
                    if "字符已压缩为任务相关摘要" in text:
                        yield normalize(text)
        elif client == "gemini":
            for part in item.get("parts", []):
                if "text" in part:
                    yield normalize(part["text"])
        elif item.get("role") in ("assistant", "user", "developer"):
            yield from (normalize(v) for v in strings(item.get("content")))


def _history_sha(client, data):
    field = {"codex": "input", "gemini": "contents"}.get(client, "messages")
    canon = json.dumps(data.get(field) or [], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(canon).hexdigest()[:16]


def _fault_body(client, code):
    msg = "transient_unavailable"
    if client == "gemini":
        return json.dumps({"error": {"code": code, "message": msg, "status": "UNAVAILABLE"}}).encode("utf-8")
    if client == "hop":
        return json.dumps({"type": "error", "error": {"type": "overloaded_error", "message": msg}}).encode("utf-8")
    return json.dumps({"error": {"message": msg, "type": "server_error", "code": msg}}).encode("utf-8")


def _parse_rows(payload):
    text = payload.decode("utf-8", errors="replace").strip()
    if text.startswith(("data:", "event:", ":")):
        rows = []
        for line in text.splitlines():
            if line.startswith("data:") and line[5:].strip() not in ("", "[DONE]"):
                rows.append(json.loads(line[5:]))
        return rows, True
    data = json.loads(text)
    return (data if isinstance(data, list) else [data]), False


def extract_tool_results(client, data):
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


def extract_work_reply_loop(client, payload):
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


class Observer:
    def __init__(self, client, folder):
        self.client = client
        self.folder = folder
        self.lock = threading.Lock()
        self.pending = []
        self.seq = 0
        self.opening = None
        self.turn_steps = {}
        self.pending_calls = {}
        self.last_result_count = 0
        self.faulted_turns = set()
        self.awaiting_retry = {}
        self.stats = dict(
            summary_requests=0, work_requests=0, deliveries=[], uses=[], parse_errors=0,
            loop_trace=[], loop_summary=dict(total_steps=0, tool_continuations=0, turns_terminated_cleanly=0, by_turn=[]),
            injected_faults=[], native_retries=[], prior_history_reloaded_turns=[],
        )
        self.save()

    def save(self):
        temp = self.folder / "receipt.tmp"
        temp.write_text(json.dumps(self.stats))
        temp.replace(self.folder / "receipt.json")

    def _recompute_loop_summary(self):
        lt = self.stats["loop_trace"]
        by_turn = []
        for t in sorted({r["turn"] for r in lt}):
            rows = [r for r in lt if r["turn"] == t]
            conts = sum(1 for r in rows if r["transition"] == "continue_pending_tools" and r["matched_results"] > 0)
            last = rows[-1]
            clean_term = last["pending_calls"] == 0 and last["transition"] == "terminate_turn"
            by_turn.append(dict(
                turn=t, steps=len(rows),
                pending_tool_calls=sum(r["pending_calls"] for r in rows),
                matched_tool_results=sum(r["matched_results"] for r in rows),
                continuations=conts,
                final_finish_reason=last["finish_reason"],
                clean_terminated=clean_term,
            ))
        self.stats["loop_summary"] = dict(
            total_steps=len(lt),
            tool_continuations=sum(x["continuations"] for x in by_turn),
            turns_terminated_cleanly=sum(1 for x in by_turn if x["clean_terminated"]),
            by_turn=by_turn,
        )

    def completed_work(self, seq, turn, step_in_turn, started, payload):
        rid, pending, finish = extract_work_reply_loop(self.client, payload)
        clean_set = {"completed", "stop", "STOP", "end_turn"}
        transition = "awaiting_tool_results" if pending else ("terminate_turn" if finish in clean_set else "terminate_limit")
        with self.lock:
            self.stats["loop_trace"].append(dict(
                seq=seq, turn=turn, step_in_turn=step_in_turn,
                response_id=str(rid or f"r{seq}")[:64],
                pending_calls=len(pending), matched_results=0,
                finish_reason=str(finish or "unknown"),
                transition=transition, at=started,
            ))
            if pending:
                self.pending_calls[turn] = (len(self.stats["loop_trace"]) - 1, pending)
            self._recompute_loop_summary()
            self.save()

    def error(self):
        with self.lock:
            self.stats["parse_errors"] += 1
            self.save()

    def observe(self, data, started):
        phase = json.loads((self.folder / "phase.json").read_text())
        tno = phase["turn"]
        kind = request_kind(self.client, data)
        inject_now = 0
        retry_info = None
        step_in_turn = 0
        with self.lock:
            self.seq += 1
            seq = self.seq
            if kind == "summary":
                self.stats["summary_requests"] += 1
            elif kind == "work":
                self.stats["work_requests"] += 1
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
                    self._recompute_loop_summary()
                self.last_result_count = max(self.last_result_count, res_cnt)
                self.turn_steps[tno] = self.turn_steps.get(tno, 0) + 1
                step_in_turn = self.turn_steps[tno]
                texts = list(history_texts(self.client, data))
                target = phase["message"]
                if tno == 1:
                    self.opening = target
                if tno not in self.stats["deliveries"]:
                    for v in strings(data.get("messages") or data.get("input") or data.get("contents")):
                        nv = normalize(v)
                        nv_un = normalize(v.replace("\\n", "\n").replace("\\t", "\t").replace('\\"', '"'))
                        if target in nv or target in nv_un:
                            self.stats["deliveries"].append(tno)
                            break
                if M08_ANCHOR and tno >= 2 and tno not in self.stats["prior_history_reloaded_turns"]:
                    field = {"codex": "input", "gemini": "contents"}.get(self.client, "messages")
                    all_blob = normalize(" ".join(strings(data.get(field) or [])))
                    if M08_ANCHOR in all_blob:
                        self.stats["prior_history_reloaded_turns"].append(tno)
                matched = next(
                    ((i, s) for i, s in reversed(self.pending) if any(s in v for v in texts)),
                    None,
                )
                if matched:
                    i, s = matched
                    self.stats["uses"].append(dict(
                        summary_request=i,
                        work_request=seq,
                        turn=tno,
                        at=started,
                        opening_retained=any(self.opening and self.opening in v for v in texts),
                        summary_sha256=hashlib.sha256(s.encode()).hexdigest(),
                    ))
                self.pending.clear()
                if tno in FAULT_TURNS:
                    h = _history_sha(self.client, data)
                    if tno in self.awaiting_retry:
                        fseq, fat, fcode, fh = self.awaiting_retry[tno]
                        if h == fh:
                            retry_info = (fseq, seq, tno, fcode, round(started - fat, 3), h)
                        else:
                            self.stats["injected_faults"].append(dict(note="history_changed_no_match", seq=seq, turn=tno, got=h, want=fh))
                            self.awaiting_retry.pop(tno, None)
                    elif tno not in self.faulted_turns:
                        self.faulted_turns.add(tno)
                        self.awaiting_retry[tno] = (seq, started, FAULT_HTTP_STATUS, h)
                        self.stats["injected_faults"].append(dict(seq=seq, turn=tno, at=started, status=FAULT_HTTP_STATUS, layer="harness_llm_transport", history_sha256=h))
                        inject_now = FAULT_HTTP_STATUS
            self.save()
            return kind, seq, tno, step_in_turn, inject_now, retry_info

    def completed(self, seq, payload):
        text = reply_text(self.client, payload)
        if not text:
            self.error()
            return
        with self.lock:
            self.pending.append((seq, text))


class Gateway(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(360)
        self.sock.connect(self.host)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def body(self):
        if self.headers.get("Transfer-Encoding", "").lower() != "chunked":
            n = int(self.headers.get("Content-Length", 0))
            if not 0 <= n <= LIMIT:
                raise ValueError("Invalid body length")
            return self.rfile.read(n)
        chunks = bytearray()
        while True:
            size = int(self.rfile.readline(256).split(b";")[0].strip(), 16)
            if not 0 <= size <= LIMIT - len(chunks):
                raise ValueError("Invalid chunk length")
            if not size:
                return bytes(chunks)
            chunks.extend(self.rfile.read(size))
            self.rfile.read(2)

    def do_GET(self):
        self.forward()

    def do_POST(self):
        self.forward()

    def forward(self):
        start = time.time()
        observer = self.server.observer
        raw = self.body()
        kind, turn_no, step_no, retry_info = "other", 0, 0, None
        if raw and ":countTokens" not in self.path:
            try:
                data = raw
                if self.headers.get("Content-Encoding") == "zstd":
                    lib = ctypes.CDLL("libzstd.so.1")
                    buf = ctypes.create_string_buffer(LIMIT)
                    n = lib.ZSTD_decompress(buf, LIMIT, raw, len(raw))
                    if not 0 < n <= LIMIT:
                        raise ValueError("Malformed zstd request")
                    data = buf.raw[:n]
                kind, seq, turn_no, step_no, inject_now, retry_info = observer.observe(json.loads(data), start)
                if inject_now:
                    payload_err = _fault_body(observer.client, inject_now)
                    self.send_response(inject_now)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Retry-After", "1")
                    self.send_header("Content-Length", str(len(payload_err)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(payload_err)
                    return
            except Exception:
                observer.error()
        upstream = Gateway(str(self.server.destination))
        try:
            omit = {"connection", "transfer-encoding", "content-length", "accept-encoding"}
            headers = {k: v for k, v in self.headers.items() if k.lower() not in omit}
            headers.update({"Connection": "close", "Accept-Encoding": "identity"})
            upstream.request(self.command, self.path, raw, headers)
            reply = upstream.getresponse()
            self.send_response(reply.status)
            for k, v in reply.getheaders():
                if k.lower() not in omit | {"server", "date"}:
                    self.send_header(k, v)
            self.send_header("Connection", "close")
            self.end_headers()
            collected = bytearray()
            while chunk := reply.read1(65536):
                if kind in ("summary", "work") and len(collected) <= LIMIT:
                    collected.extend(chunk)
                self.wfile.write(chunk)
            if kind == "work" and reply.status == 200:
                try:
                    observer.completed_work(seq, turn_no, step_no, start, collected)
                except Exception:
                    observer.error()
                if retry_info:
                    fseq, rseq, tno, fcode, backoff, fh = retry_info
                    with observer.lock:
                        if observer.awaiting_retry.get(tno, (None,))[0] == fseq:
                            observer.awaiting_retry.pop(tno, None)
                            observer.stats["native_retries"].append(dict(
                                fault_seq=fseq, retry_seq=rseq, turn=tno, status_injected=fcode,
                                retry_status=200, backoff_s=backoff, history_sha256=fh,
                                recovered_at=time.time(), layer="harness_llm_transport",
                            ))
                            observer.save()
            if kind == "summary" and reply.status == 200:
                try:
                    observer.completed(seq, collected)
                except Exception:
                    observer.error()
        except (BrokenPipeError, ConnectionResetError):
            return
        finally:
            upstream.close()


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 32


@contextmanager
def monitor(folder, client, upstream):
    path = folder / "observed.sock"
    if not upstream.is_socket() or upstream.resolve().name in {"docker.sock", "containerd.sock", "podman.sock"}:
        raise ValueError("Expected a dedicated model gateway")
    with Server(str(path), Handler) as server:
        server.observer = Observer(client, folder)
        server.destination = upstream.resolve()
        os.chmod(path, 0o666)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield path
        finally:
            server.shutdown()
            thread.join()

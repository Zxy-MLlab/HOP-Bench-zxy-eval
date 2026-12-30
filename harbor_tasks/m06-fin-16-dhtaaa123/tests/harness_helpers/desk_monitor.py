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
    """Require the client's native summarizer prompt, not a token count or a user claim."""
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
                parts.extend(
                    p["text"]
                    for p in item.get("content", [])
                    if p.get("type") == "output_text"
                )
        elif client == "opencode":
            for item in r.get("choices", [])[:1]:
                parts.append(
                    (item.get("delta") or item.get("message") or {}).get("content")
                    or ""
                )
        elif client == "gemini":
            for c in r.get("candidates", [])[:1]:
                parts.extend(
                    p["text"]
                    for p in c.get("content", {}).get("parts", [])
                    if "text" in p and not p.get("thought")
                )
        else:
            parts.extend(
                p["text"] for p in r.get("content", []) if p.get("type") == "text"
            )
            if r.get("type") == "content_block_delta":
                parts.append(r["delta"].get("text", ""))
    return normalize("".join(parts))


def history(client, data):
    """Look in conversation history only. Tool definitions never prove adoption."""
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


class Observer:
    def __init__(self, client, folder):
        self.client = client
        self.folder = folder
        self.lock = threading.Lock()
        self.pending = []
        self.seq = 0
        self.opening = None
        self.faulted_turns = set()
        self.awaiting_retry = {}
        self.stats = dict(
            summary_requests=0, work_requests=0, deliveries=[], uses=[], parse_errors=0, injected_faults=[], native_retries=[]
        )
        self.save()

    def save(self):
        temp = self.folder / "receipt.tmp"
        temp.write_text(json.dumps(self.stats))
        temp.replace(self.folder / "receipt.json")

    def error(self):
        with self.lock:
            self.stats["parse_errors"] += 1
            self.save()

    def observe(self, data, started):
        phase = json.loads((self.folder / "phase.json").read_text())
        kind = request_kind(self.client, data)
        with self.lock:
            self.seq += 1
            seq = self.seq
            if kind == "summary":
                self.stats["summary_requests"] += 1
            elif kind == "work":
                self.stats["work_requests"] += 1
                texts = list(history(self.client, data))
                # HOP wraps the step input in an envelope and may JSON-escape
                # newlines. Check the exact normalized statement in either form.
                target = phase["message"]
                if phase["turn"] == 1:
                    self.opening = target
                if phase["turn"] not in self.stats["deliveries"]:
                    for v in strings(
                        data.get("messages")
                        or data.get("input")
                        or data.get("contents")
                    ):
                        nv = normalize(v)
                        nv_un = normalize(v.replace("\\n", "\n").replace("\\t", "\t").replace('\\"', '"'))
                        if target in nv or target in nv_un:
                            self.stats["deliveries"].append(phase["turn"])
                            break
                # A retry or the draft and review of a Gemini summary can
                # supply at most one adopted summary in this work request.
                matched = next(
                    (
                        (i, s)
                        for i, s in reversed(self.pending)
                        if any(s in v for v in texts)
                    ),
                    None,
                )
                if matched:
                    i, s = matched
                    self.stats["uses"].append(
                        dict(
                            summary_request=i,
                            work_request=seq,
                            turn=phase["turn"],
                            at=started,
                            opening_retained=any(
                                self.opening and self.opening in v for v in texts
                            ),
                            summary_sha256=hashlib.sha256(s.encode()).hexdigest(),
                        )
                    )
                self.pending.clear()
            tno = phase["turn"]
            inject_now = 0
            retry_info = None
            if kind == "work" and tno in (2, 3):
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
            return kind, seq, inject_now, retry_info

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
        kind, retry_info = "other", None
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
                kind, seq, inject_now, retry_info = observer.observe(json.loads(data), start)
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
            omit = {
                "connection",
                "transfer-encoding",
                "content-length",
                "accept-encoding",
            }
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
                if kind == "summary" and len(collected) <= LIMIT:
                    collected.extend(chunk)
                self.wfile.write(chunk)
            if retry_info and reply.status == 200:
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
            # A discarded reply is not proof of adoption.
            return
        finally:
            upstream.close()


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 32


@contextmanager
def monitor(folder, client, upstream):
    path = folder / "observed.sock"
    if not upstream.is_socket() or upstream.resolve().name in {
        "docker.sock",
        "containerd.sock",
        "podman.sock",
    }:
        raise ValueError("Expected a dedicated model gateway")
    with Server(str(path), Handler) as server:
        server.observer = Observer(client, folder)
        server.destination = upstream.resolve()
        os.chmod(
            path, 0o666
        )  # the host directory is private, only this socket is mounted
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield path
        finally:
            server.shutdown()
            thread.join()


FAULT_HTTP_STATUS = 503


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

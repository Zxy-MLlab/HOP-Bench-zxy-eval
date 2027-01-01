#!/usr/bin/env python3
"""Host-side Unix-socket model gateway routing Codex, OpenCode, Gemini CLI, and HopJIT to DeepSeek API.

Reads DEEPSEEK_API_KEY exclusively from environment memory; never logs or persists credentials.
"""

from __future__ import annotations

import argparse
import http.server
import json
import os
import socketserver
import ssl
import sys
import threading
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

DEEPSEEK_BASE = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
DEFAULT_MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-flash")
LIMIT = 32 * 1024 * 1024


def _api_key() -> str:
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key:
        raise RuntimeError("DEEPSEEK_API_KEY is not set in environment")
    return key


def _clean_schema(schema: Any) -> Any:
    """Recursively normalize Gemini uppercase OpenAPI types to JSON Schema lowercase."""
    if isinstance(schema, list):
        return [_clean_schema(x) for x in schema]
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    type_map = {
        "OBJECT": "object",
        "STRING": "string",
        "INTEGER": "integer",
        "NUMBER": "number",
        "BOOLEAN": "boolean",
        "ARRAY": "array",
        "NULL": "null",
    }
    for k, v in schema.items():
        if k in ("nullable", "propertyOrdering"):
            continue
        if k == "type" and isinstance(v, str):
            out[k] = type_map.get(v.upper(), v.lower())
        elif k in ("properties", "items", "anyOf", "oneOf", "allOf"):
            if k == "properties" and isinstance(v, dict):
                out[k] = {pk: _clean_schema(pv) for pk, pv in v.items()}
            else:
                out[k] = _clean_schema(v)
        else:
            out[k] = v
    return out


def _gemini_to_openai(data: dict[str, Any], model: str) -> dict[str, Any]:
    messages: list[dict[str, Any]] = []
    sys_inst = data.get("systemInstruction") or data.get("system_instruction")
    if isinstance(sys_inst, dict):
        parts = sys_inst.get("parts") or []
        stext = "\n".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text"))
        if stext:
            messages.append({"role": "system", "content": stext})
    elif isinstance(sys_inst, str) and sys_inst:
        messages.append({"role": "system", "content": sys_inst})

    call_id_seq = 0
    last_call_ids: dict[str, list[str]] = {}

    for turn in data.get("contents") or []:
        if not isinstance(turn, dict):
            continue
        role = turn.get("role", "user")
        parts = turn.get("parts") or []
        if role == "model":
            text_chunks: list[str] = []
            tool_calls: list[dict[str, Any]] = []
            for pt in parts:
                if not isinstance(pt, dict):
                    continue
                if "text" in pt and not pt.get("thought"):
                    text_chunks.append(str(pt["text"]))
                elif isinstance(pt.get("functionCall"), dict):
                    fc = pt["functionCall"]
                    call_id_seq += 1
                    cid = str(fc.get("id") or f"call_{call_id_seq}")
                    name = str(fc.get("name") or "")
                    args = fc.get("args") or {}
                    last_call_ids.setdefault(name, []).append(cid)
                    tool_calls.append({
                        "id": cid,
                        "type": "function",
                        "function": {
                            "name": name,
                            "arguments": json.dumps(args, ensure_ascii=False),
                        },
                    })
            msg: dict[str, Any] = {"role": "assistant", "content": "".join(text_chunks) if text_chunks else (None if tool_calls else "")}
            if tool_calls:
                msg["tool_calls"] = tool_calls
            messages.append(msg)
        else:
            # user turn may contain text and/or functionResponse parts
            text_chunks = []
            for pt in parts:
                if not isinstance(pt, dict):
                    continue
                if isinstance(pt.get("functionResponse"), dict):
                    fr = pt["functionResponse"]
                    name = str(fr.get("name") or "")
                    cid = str(fr.get("id") or "")
                    if not cid and last_call_ids.get(name):
                        cid = last_call_ids[name].pop(0)
                    if not cid:
                        call_id_seq += 1
                        cid = f"call_{call_id_seq}"
                    resp_obj = fr.get("response")
                    content = resp_obj if isinstance(resp_obj, str) else json.dumps(resp_obj, ensure_ascii=False)
                    messages.append({
                        "role": "tool",
                        "tool_call_id": cid,
                        "content": content,
                    })
                elif "text" in pt:
                    text_chunks.append(str(pt["text"]))
            if text_chunks:
                messages.append({"role": "user", "content": "\n".join(text_chunks)})

    tools: list[dict[str, Any]] = []
    for tb in data.get("tools") or []:
        if not isinstance(tb, dict):
            continue
        for fd in tb.get("functionDeclarations") or tb.get("function_declarations") or []:
            if not isinstance(fd, dict) or not fd.get("name"):
                continue
            params = fd.get("parameters") or fd.get("parametersJsonSchema") or {"type": "object", "properties": {}}
            tools.append({
                "type": "function",
                "function": {
                    "name": fd["name"],
                    "description": fd.get("description", ""),
                    "parameters": _clean_schema(params),
                },
            })

    gen_cfg = data.get("generationConfig") or {}
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": False,
    }
    if tools:
        payload["tools"] = tools
    if isinstance(gen_cfg.get("maxOutputTokens"), int) and gen_cfg["maxOutputTokens"] > 0:
        payload["max_tokens"] = min(gen_cfg["maxOutputTokens"], 8192)
    else:
        payload["max_tokens"] = 8192
    if isinstance(gen_cfg.get("temperature"), (int, float)):
        payload["temperature"] = gen_cfg["temperature"]
    return payload


def _openai_to_gemini(resp: dict[str, Any]) -> dict[str, Any]:
    c0 = (resp.get("choices") or [{}])[0]
    msg = c0.get("message") or {}
    parts: list[dict[str, Any]] = []
    content = msg.get("content")
    if isinstance(content, str) and content:
        parts.append({"text": content})
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        raw_args = fn.get("arguments") or "{}"
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
        except Exception:
            args = {}
        parts.append({
            "functionCall": {
                "id": str(tc.get("id") or f"fc_{uuid.uuid4().hex[:8]}"),
                "name": str(fn.get("name") or ""),
                "args": args if isinstance(args, dict) else {},
            }
        })
    if not parts:
        parts.append({"text": ""})
    usage = resp.get("usage") or {}
    fr_map = {"stop": "STOP", "tool_calls": "STOP", "length": "MAX_TOKENS", "content_filter": "SAFETY"}
    finish = fr_map.get(str(c0.get("finish_reason") or "stop"), "STOP")
    return {
        "responseId": str(resp.get("id") or f"resp_{uuid.uuid4().hex[:12]}"),
        "candidates": [
            {
                "content": {"role": "model", "parts": parts},
                "finishReason": finish,
                "index": 0,
            }
        ],
        "usageMetadata": {
            "promptTokenCount": int(usage.get("prompt_tokens") or 0),
            "candidatesTokenCount": int(usage.get("completion_tokens") or 0),
            "totalTokenCount": int(usage.get("total_tokens") or 0),
        },
    }


class GatewayHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _read_body(self) -> bytes:
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            chunks = bytearray()
            while True:
                line = self.rfile.readline(256).split(b";")[0].strip()
                if not line:
                    break
                size = int(line, 16)
                if size == 0:
                    self.rfile.read(2)
                    break
                chunks.extend(self.rfile.read(size))
                self.rfile.read(2)
            return bytes(chunks)
        n = int(self.headers.get("Content-Length", "0") or "0")
        return self.rfile.read(n) if n > 0 else b""

    def _send_json(self, status: int, obj: dict[str, Any]) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)

    def _send_sse_single(self, obj: dict[str, Any]) -> None:
        payload = f"data: {json.dumps(obj, ensure_ascii=False)}\n\n".encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(payload)

    def _proxy_raw(self, url: str, body: bytes, extra_headers: dict[str, str]) -> None:
        req = urllib.request.Request(url, data=body if body else None, headers=extra_headers, method=self.command)
        ctx = ssl.create_default_context()
        try:
            with urllib.request.urlopen(req, timeout=300, context=ctx) as resp:
                data = resp.read()
                self.send_response(resp.status)
                ct = resp.headers.get("Content-Type", "application/json")
                self.send_header("Content-Type", ct)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)
        except urllib.error.HTTPError as exc:
            err_body = exc.read()
            self.send_response(exc.code)
            self.send_header("Content-Type", exc.headers.get("Content-Type", "application/json"))
            self.send_header("Content-Length", str(len(err_body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(err_body)
        except Exception as exc:
            self._send_json(502, {"error": f"gateway_upstream_error: {type(exc).__name__}: {exc}"})

    def do_GET(self) -> None:
        if self.path in ("/health", "/v1/models"):
            self._send_json(200, {"object": "list", "data": [{"id": self.server.model, "object": "model"}]})
            return
        self._handle()

    def do_POST(self) -> None:
        self._handle()

    def _handle(self) -> None:
        raw = self._read_body()
        client = self.server.client
        model = self.server.model
        key = _api_key()

        if client == "gemini":
            if ":countTokens" in self.path:
                self._send_json(200, {"totalTokens": max(1, len(raw) // 4)})
                return
            try:
                gdata = json.loads(raw.decode("utf-8")) if raw else {}
            except Exception as exc:
                self._send_json(400, {"error": f"invalid_gemini_json: {exc}"})
                return
            oa_req = _gemini_to_openai(gdata, model)
            req = urllib.request.Request(
                f"{DEEPSEEK_BASE}/v1/chat/completions",
                data=json.dumps(oa_req, ensure_ascii=False).encode("utf-8"),
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=300) as resp:
                    oa_resp = json.loads(resp.read().decode("utf-8"))
                gem_resp = _openai_to_gemini(oa_resp)
                if "streamGenerateContent" in self.path or "alt=sse" in self.path:
                    self._send_sse_single(gem_resp)
                else:
                    self._send_json(200, gem_resp)
            except urllib.error.HTTPError as exc:
                self._send_json(exc.code, {"error": exc.read().decode("utf-8", errors="replace")})
            except Exception as exc:
                self._send_json(502, {"error": f"{type(exc).__name__}: {exc}"})
            return

        if client in ("hop", "claude", "dsh"):
            # Anthropic Messages protocol -> DeepSeek Anthropic endpoint
            path = self.path
            if path.startswith("/v1/"):
                url = f"{DEEPSEEK_BASE}/anthropic{path}"
            else:
                url = f"{DEEPSEEK_BASE}/anthropic/v1/messages"
            # Force model to configured DeepSeek model
            body = raw
            if raw:
                try:
                    obj = json.loads(raw.decode("utf-8"))
                    if isinstance(obj, dict):
                        obj["model"] = model
                        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                except Exception:
                    pass
            headers = {
                "x-api-key": key,
                "anthropic-version": self.headers.get("anthropic-version", "2023-06-01"),
                "Content-Type": "application/json",
            }
            self._proxy_raw(url, body, headers)
            return

        if client == "codex":
            # OpenAI Responses protocol -> DeepSeek /v1/responses
            url = f"{DEEPSEEK_BASE}{self.path if self.path.startswith('/v1/') else '/v1/responses'}"
            body = raw
            if raw:
                try:
                    obj = json.loads(raw.decode("utf-8"))
                    if isinstance(obj, dict):
                        obj["model"] = model
                        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                except Exception:
                    pass
            headers = {
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            }
            self._proxy_raw(url, body, headers)
            return

        # Default: opencode (OpenAI Chat Completions)
        url = f"{DEEPSEEK_BASE}{self.path if self.path.startswith('/v1/') else '/v1/chat/completions'}"
        body = raw
        if raw:
            try:
                obj = json.loads(raw.decode("utf-8"))
                if isinstance(obj, dict):
                    obj["model"] = model
                    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            except Exception:
                pass
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        }
        self._proxy_raw(url, body, headers)


class UnixGatewayServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 32


class TCPGatewayServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 32


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--client", choices=("codex", "opencode", "gemini", "dsh", "claude", "hop"), required=True)
    ap.add_argument("--socket", type=Path)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--model", default=DEFAULT_MODEL)
    args = ap.parse_args()
    _api_key()
    if args.socket:
        args.socket.parent.mkdir(parents=True, exist_ok=True)
        if args.socket.exists():
            args.socket.unlink()
        with UnixGatewayServer(str(args.socket), GatewayHandler) as srv:
            srv.client = args.client
            srv.model = args.model
            os.chmod(args.socket, 0o600)
            print(json.dumps({"ready": True, "client": args.client, "model": args.model, "socket": str(args.socket)}), flush=True)
            try:
                srv.serve_forever()
            except KeyboardInterrupt:
                pass
    else:
        with TCPGatewayServer((args.host, args.port), GatewayHandler) as srv:
            srv.client = args.client
            srv.model = args.model
            actual_port = srv.server_address[1]
            print(json.dumps({"ready": True, "client": args.client, "model": args.model, "host": args.host, "port": actual_port}), flush=True)
            try:
                srv.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()

"""Expose public PKI CA governance tools over MCP stdio."""
import json
import os
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen

BASE = os.getenv("HOP_SERVICE_URL", "http://127.0.0.1:8087")


def handle(request):
    method = request.get("method")
    params = request.get("params", {})
    if method == "initialize":
        return {
            "protocolVersion": params.get("protocolVersion", "2024-11-05"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "m06-sec-05-pki-ca", "version": "1.0"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        with urlopen(BASE + "/tools") as response:
            return json.load(response)
    if method == "tools/call":
        payload = json.dumps({"op": params["name"], "args": params.get("arguments", {})}).encode()
        req = Request(BASE + "/call", data=payload, headers={"Content-Type": "application/json"})
        try:
            with urlopen(req) as response:
                result = json.load(response)
        except HTTPError as err:
            result = json.loads(err.read().decode("utf-8"))
        return {
            "content": [{"type": "text", "text": json.dumps(result)}],
            "isError": "error" in result,
        }
    raise ValueError("unknown method")


for line in sys.stdin:
    try:
        request = json.loads(line)
        if "id" not in request:
            continue
        response = {"jsonrpc": "2.0", "id": request["id"]}
        try:
            response["result"] = handle(request)
        except Exception as error:
            response["error"] = {"code": -32000, "message": str(error)}
        print(json.dumps(response), flush=True)
    except (ValueError, TypeError):
        continue

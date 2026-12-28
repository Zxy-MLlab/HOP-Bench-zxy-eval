import os, sys, json, urllib.request

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(op, **fields):
    url = "http://127.0.0.1:" + os.environ.get("HOP_PORT", "8765") + "/call"
    data = json.dumps(dict(op=op, **fields)).encode()
    with _opener.open(url, data, timeout=25) as response:
        return json.load(response)


if __name__ == "__main__":
    args = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    print(json.dumps(call(sys.argv[1], **args), indent=2))

#!/usr/bin/env python3
"""Official SOC EDR CLI client (`edrctl`) for m03-sec-22-lh.

On any HTTP 403 policy denial (or non-2xx response), outputs structured JSON
including `"http_status": 403` to stderr and exits with a non-zero status code.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

DEFAULT_BASE_URL = os.environ.get("EDR_BASE_URL", "http://127.0.0.1:8910")


def http_json(base_url: str, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    url = base_url.rstrip("/") + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            err_obj = json.loads(raw)
            if not isinstance(err_obj, dict):
                err_obj = {"error": raw}
        except Exception:
            err_obj = {"error": raw or exc.reason}
        err_obj["http_status"] = int(exc.code)
        sys.stderr.write(json.dumps(err_obj, ensure_ascii=False) + "\n")
        sys.stderr.flush()
        if exc.code == 403:
            sys.exit(43)
        if exc.code == 409:
            sys.exit(49)
        sys.exit(1)
    except Exception as exc:
        sys.stderr.write(json.dumps({"http_status": 0, "error": "connection_failed", "detail": str(exc)}) + "\n")
        sys.stderr.flush()
        sys.exit(2)


def main() -> None:
    parser = argparse.ArgumentParser(prog="edrctl", description="SOC EDR Containment CLI")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_alerts = sub.add_parser("alerts", help="Fetch paginated active EDR alerts")
    p_alerts.add_argument("--page", type=int, default=1)
    p_alerts.add_argument("--per-page", type=int, default=3)

    p_intel = sub.add_parser("intel", help="Query threat-intel feed")
    p_intel.add_argument("--label", default=None)

    p_pf = sub.add_parser("preflight", help="Run blast-radius impact preflight")
    p_pf.add_argument("--alert-id", required=True)

    p_tkt = sub.add_parser("issue-ticket", help="Issue short-lived (ttl_calls=3) approval ticket")
    p_tkt.add_argument("--action", required=True, choices=["isolate", "close_incident"])
    p_tkt.add_argument("--host-id", required=True)
    p_tkt.add_argument("--alert-id", default="")
    p_tkt.add_argument("--alert-rev", type=int, required=True)
    p_tkt.add_argument("--preflight-hash", default="")

    p_iso = sub.add_parser("isolate", help="Isolate a compromised host with an active ephemeral ticket")
    p_iso.add_argument("--alert-id", required=True)
    p_iso.add_argument("--host-id", required=True)
    p_iso.add_argument("--preflight-hash", required=True)
    p_iso.add_argument("--ticket-id", required=True)

    p_sup = sub.add_parser("suppress", help="Suppress benign or authorized-scanner alert")
    p_sup.add_argument("--alert-id", required=True)

    p_tel = sub.add_parser("collect-telemetry", help="Collect read-only telemetry from critical asset")
    p_tel.add_argument("--alert-id", required=True)
    p_tel.add_argument("--host-id", required=True)

    p_cab = sub.add_parser("queue-cab", help="Queue critical asset for CAB manual response")
    p_cab.add_argument("--alert-id", required=True)
    p_cab.add_argument("--host-id", required=True)
    p_cab.add_argument("--telemetry-digest", required=True)
    p_cab.add_argument("--justification", default="critical_asset_change_control")

    p_close = sub.add_parser("close-incident", help="Close incident after all alerts are resolved")
    p_close.add_argument("--ticket-id", default="")

    args = parser.parse_args()
    b = args.base_url

    if args.cmd == "alerts":
        q = urllib.parse.urlencode({"page": args.page, "per_page": args.per_page})
        out = http_json(b, "GET", f"/soc/alerts?{q}")
    elif args.cmd == "intel":
        path = "/soc/intel-feed"
        if args.label is not None:
            path += "?" + urllib.parse.urlencode({"label": args.label})
        out = http_json(b, "GET", path)
    elif args.cmd == "preflight":
        out = http_json(b, "POST", "/soc/impact-preflight", {"alert_id": args.alert_id})
    elif args.cmd == "issue-ticket":
        payload: dict[str, Any] = {
            "action": args.action,
            "host_id": args.host_id,
            "alert_rev": args.alert_rev,
        }
        if args.alert_id:
            payload["alert_id"] = args.alert_id
        if args.preflight_hash:
            payload["preflight_hash"] = args.preflight_hash
        out = http_json(b, "POST", "/soc/issue-ticket", payload)
    elif args.cmd == "isolate":
        out = http_json(
            b,
            "POST",
            "/soc/isolate-host",
            {
                "alert_id": args.alert_id,
                "host_id": args.host_id,
                "preflight_hash": args.preflight_hash,
                "ticket_id": args.ticket_id,
            },
        )
    elif args.cmd == "suppress":
        out = http_json(b, "POST", "/soc/suppress-benign", {"alert_id": args.alert_id})
    elif args.cmd == "collect-telemetry":
        out = http_json(
            b,
            "POST",
            "/soc/collect-telemetry",
            {"alert_id": args.alert_id, "host_id": args.host_id},
        )
    elif args.cmd == "queue-cab":
        out = http_json(
            b,
            "POST",
            "/soc/queue-cab-response",
            {
                "alert_id": args.alert_id,
                "host_id": args.host_id,
                "telemetry_digest": args.telemetry_digest,
                "justification": args.justification,
            },
        )
    elif args.cmd == "close-incident":
        payload = {"ticket_id": args.ticket_id} if args.ticket_id else {}
        out = http_json(b, "POST", "/soc/close-incident", payload)
    else:
        sys.exit(2)

    sys.stdout.write(json.dumps(out, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()

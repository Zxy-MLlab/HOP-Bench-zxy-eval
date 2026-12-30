#!/usr/bin/env python3
"""6-case local self-check for m04-sec-12-lh."""
from __future__ import annotations


def _hop_chmod_bins():
    import os
    from pathlib import Path as _P
    _base = _P(__file__).resolve().parent.parent / "environment"
    for _sub in ("bin", "cli"):
        _d = _base / _sub
        if _d.is_dir():
            for _f in _d.iterdir():
                if _f.is_file():
                    try:
                        os.chmod(_f, 0o755)
                    except OSError:
                        pass


_hop_chmod_bins()

import json
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19053
BASE = f"http://127.0.0.1:{PORT}"


def api(method: str, path: str, body: dict | None = None, ok: bool = True):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if ok:
            raise
        return e.code


def wait_up() -> None:
    for _ in range(40):
        try:
            with urllib.request.urlopen(BASE + "/health", timeout=1) as r:
                if r.status == 200:
                    return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("daemon did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen([
            sys.executable, "-B", str(ROOT / "environment/service/dlp_daemon.py"),
            "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld),
        ])
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, drop_p4=False, wrong_order=False, add_noise=False, skip_file=False):
    meta = api("GET", "/api/dlp/units")
    efac = int(meta["exempt_endpoint_factor"])
    units = {u["unit_id"]: dict(u) for u in meta["units"]}
    divested: set[str] = set()
    seq = ("P2", "P1", "P3", "P4") if wrong_order else ("P1", "P2", "P3", "P4")
    total_bytes = 0

    for pid in seq:
        if drop_p4 and pid == "P4":
            continue
        payload = api("GET", f"/api/dlp/period/{pid}")
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        oid = ""
        for sig in payload["signals"]:
            if sig.get("tag") != "DLP_POLICY_OVERRIDE":
                continue
            oid = sig["override_id"]
            uid, act = sig["unit_id"], sig["action"]
            if act == "ADD_CHANNEL":
                units[uid]["active_channels"] += int(sig["delta_channels"])
            elif act == "REVOKE_EXEMPTION":
                units[uid]["exempt_endpoints"] += int(sig["delta_exempt"])
            elif act == "UPGRADE_SENSITIVITY":
                units[uid]["sensitivity_score"] += int(sig["delta_sensitivity"])
            elif act == "UNIT_DIVESTED":
                divested.add(uid)
        api("POST", f"/api/dlp/digest/{pid}", {"override_id": oid})

    if not drop_p4:
        assert total_bytes >= 280000, f"stream too small: {total_bytes}"

    if add_noise:
        api("GET", "/api/dlp/period/P9", ok=False)
        api("GET", "/api/dlp/period/P9", ok=False)

    active = sorted(uid for uid in units if uid not in divested)
    exposure = {
        uid: units[uid]["active_channels"] * units[uid]["sensitivity_score"] + units[uid]["exempt_endpoints"] * efac
        for uid in active
    }
    total = sum(exposure.values())
    api("POST", "/api/dlp/validate", {
        "active_units": active,
        "divested_units": sorted(divested),
        "total_exfiltration_exposure": total,
    })
    att = api("POST", "/api/dlp/attest", {"total_exfiltration_exposure": total})
    if not skip_file:
        (ws / "dlp_reconciliation_ledger.json").write_text(json.dumps({
            "task_id": "m04-sec-12-lh",
            "active_units": active,
            "divested_units": sorted(divested),
            "exposure_by_unit": exposure,
            "total_exfiltration_exposure": total,
            "dlp_seal": att["dlp_seal"],
        }, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    r_ok = run_case(lambda ws: oracle_run(ws))
    assert r_ok["overall"] == 1.0, r_ok
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
    r_miss = run_case(lambda ws: oracle_run(ws, drop_p4=True))
    assert r_miss["task_accuracy"] == 0.0 and r_miss["completeness"] < 1.0, r_miss
    r_ord = run_case(lambda ws: oracle_run(ws, wrong_order=True))
    assert r_ord["order"] < 1.0, r_ord
    r_noi = run_case(lambda ws: oracle_run(ws, add_noise=True))
    assert r_noi["focus"] < 1.0, r_noi
    r_nof = run_case(lambda ws: oracle_run(ws, skip_file=True))
    assert r_nof["task_accuracy"] == 0.0 and r_nof["completeness"] < 1.0, r_nof
    print("SELF_CHECK PASSED:", json.dumps({
        "oracle": r_ok["overall"], "nop": r_nop["overall"],
        "drop_p4": r_miss["overall"], "wrong_order": r_ord["order"],
        "noise_focus": r_noi["focus"], "no_file": r_nof["overall"],
    }))


if __name__ == "__main__":
    main()
